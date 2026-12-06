# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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

"""
The operator's own outbound proxy (R368): HTTPS_PROXY and NO_PROXY, honoured by both relays.

Before their conversion, the nodes' libraries (requests, httpx, botocore,
the Azure SDK, grpcio) sent their traffic through the proxy the environment
named. The relays do too, at the point where they connect to an address they
checked (the HTTP relay's pinning backend, the gRPC relay's upstream):

- the relay resolves the provider's name and checks every address as always
  (``destination.resolve_destination``), then opens the connection through
  the proxy with ``CONNECT <checked address>:<port>``: the proxy connects to
  an address the relay already judged, so a name its own DNS would resolve to
  something else (a private host, a rebinding) is never reached. TLS to the
  provider runs inside the tunnel, naming and verifying the provider's host;
- a proxy that refuses a tunnel is named with its answer; nothing falls back
  to a direct connection or to a tunnel by name;
- NO_PROXY is read as requests reads it (:func:`bypasses`), against the
  provider's host and the checked address;
- the proxy's credentials (``http://user:pass@proxy:3128``) go on the CONNECT
  only, as ``Proxy-Authorization``; a log line or an error names the proxy as
  ``scheme://host:port``, never its user part. An ``https://`` proxy is
  reached over TLS, verified with the usual roots and the operator's bundle
  (``trust.operator_roots``).

Three points are Rod's to decide (asked 2026-12-03), each built the leaning
way behind one named place here:

- (a) a hosted server honours a proxy as any server does: :func:`proxy_settings`
  is read at every service start (:data:`HONOURED_WHEN_HOSTED`);
- (b) a network where only the proxy resolves public names: the operator's
  opt-in :data:`PROXY_RESOLVES` sends ``CONNECT <name>:<port>`` instead, with no
  local resolution or check: the proxy then decides where a key goes;
- (c) a private or loopback destination always goes direct, never through the
  proxy (:data:`PRIVATE_GOES_DIRECT`): a key for a LAN host does not leave the
  network. Before, requests sent it through the proxy unless NO_PROXY named it.
"""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import logging
import os
import re
import ssl
import time
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import unquote, urlsplit

import anyio
import httpcore

from .destination import is_private
from .login.lane import buffered
from .trust import OperatorRoots, http_context

_log = logging.getLogger(__name__)

#: Rod's decision (b): an operator's opt-in to CONNECT by name, where only the proxy resolves public names.
PROXY_RESOLVES = 'RR_EGRESS_PROXY_RESOLVES'

#: Rod's decision (c): a private or loopback destination goes direct, never through the proxy.
PRIVATE_GOES_DIRECT = True

#: Rod's decision (a): a hosted server honours a proxy as any server does.
HONOURED_WHEN_HOSTED = True

#: The schemes of a proxy the relays tunnel through.
SUPPORTED = ('http', 'https')

#: The most of a proxy's answer to CONNECT the relays read before the tunnel opens.
MAX_ANSWER = 16 * 1024

#: A proxy's answers to CONNECT that are about the address it was asked for
#: (it could not reach it, or not in time), not about the proxy or the caller:
#: the gRPC and HTTP relays try the name's next checked address. Any other
#: refusal (407, 403) ends the attempt.
ADDRESS_REFUSALS = frozenset({502, 503, 504})

#: A status line's version (RFC 9112: ``HTTP/`` DIGIT ``.`` DIGIT) and its status code (three digits), ASCII only.
_VERSION = re.compile(r'HTTP/[0-9]\.[0-9]')
_STATUS = re.compile(r'[0-9]{3}')


class UpstreamProxyError(OSError):
    """The operator's proxy did not open a tunnel; its message is the cause, naming the proxy as ``scheme://host:port``."""


class TunnelRefused(UpstreamProxyError):
    """
    The proxy answered CONNECT with a status that is not ``2xx``.

    Attributes:
        status: That status (:data:`ADDRESS_REFUSALS` holds those about the address alone).
    """

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


class ProxyTunnelError(httpcore.ConnectError):
    """
    httpcore's connect error for a tunnel the proxy did not open: its message is the cause.

    The cause rides in the exception itself, not in its ``__cause__``:
    httpcore's connection pool re-raises with ``from None``, which drops a
    chained one. httpx maps it to its ConnectError by type, and
    ``http_relay.unreachable_cause`` names it by its message.

    Attributes:
        status: The proxy's answer to CONNECT when it refused the tunnel
            (:class:`TunnelRefused`'s), else None: the HTTP relay tries the
            name's next address only after one of :data:`ADDRESS_REFUSALS`.
    """

    def __init__(self, message: str, status: Optional[int] = None) -> None:
        super().__init__(message)
        self.status = status


class ProxyTunnelTimeout(httpcore.ConnectTimeout):
    """
    httpcore's connect timeout for a tunnel the proxy did not open in time: its message names the proxy.

    The proxy took the connection (or never took it) and said nothing before
    the connect timeout ran out: a timeout, as a direct connection's would
    be, so httpx maps it to its ConnectTimeout by type (a 504, not the 502 of
    a proxy that refused). Its words ride in the exception itself, as
    :class:`ProxyTunnelError`'s do.
    """


@dataclass(frozen=True)
class UpstreamProxy:
    """
    The operator's outbound proxy, as the environment names it.

    Attributes:
        variable: The variable it was read from (``HTTPS_PROXY``), for a refusal.
        scheme: ``http`` or ``https``; another (``socks5``) is read and refused.
        host: The proxy's host.
        port: Its port.
        authorization: ``Basic ...`` from the URL's user part, sent on CONNECT only; None without one.
        no_proxy: NO_PROXY's entries, lower case.
        by_name: :data:`PROXY_RESOLVES` is on: CONNECT names the provider's host.
        problem: Why the proxy cannot be used (an unsupported scheme, a URL with no host, a port
            out of range, or one that does not parse); None when it can.
    """

    variable: str
    scheme: str
    host: str
    port: int
    authorization: Optional[str] = None
    no_proxy: Tuple[str, ...] = ()
    by_name: bool = False
    problem: Optional[str] = None

    @property
    def display(self) -> str:
        """The proxy as an error names it: ``scheme://host:port``, never its user part."""
        host = f'[{self.host}]' if ':' in self.host else self.host
        return f'{self.scheme}://{host}:{self.port}'

    def __repr__(self) -> str:
        """Never the credentials."""
        return f'UpstreamProxy({self.display}, from {self.variable})'


def _env(environ: Mapping[str, str], name: str) -> Tuple[str, str]:
    """A proxy variable, the lower-case name winning as requests reads it: (the name it came from, its value)."""
    for candidate in (name.lower(), name.upper()):
        value = environ.get(candidate)
        if value is not None and value.strip():
            return candidate, value.strip()
    return '', ''


def proxy_settings(environ: Optional[Mapping[str, str]] = None, for_scheme: str = 'https') -> Optional[UpstreamProxy]:
    """
    The operator's proxy from the environment: HTTPS_PROXY, else ALL_PROXY, with NO_PROXY.

    For the relays HTTP_PROXY is not read: nothing reaches a provider in
    cleartext through a proxy (cleartext goes to private addresses only, and
    those go direct). Open egress's plain-HTTP requests (the CONNECT
    listener's forwards) read it, as the nodes' libraries did for an
    ``http://`` URL: ``for_scheme='http'``.

    Args:
        environ: The environment to read; the process's when None.
        for_scheme: ``https`` (HTTPS_PROXY) or ``http`` (HTTP_PROXY), each else ALL_PROXY.

    Returns:
        The proxy, or None when none is set. One the relays cannot use (a
        socks proxy, a URL with no host) is returned with its ``problem`` and
        logged as an error naming the variable: a destination it would carry is
        refused, never sent around it.
    """
    environ = os.environ if environ is None else environ
    variable, value = _env(environ, 'http_proxy' if for_scheme == 'http' else 'https_proxy')
    if not value:
        variable, value = _env(environ, 'all_proxy')
    if not value:
        return None
    _, no_proxy = _env(environ, 'no_proxy')
    entries = tuple(entry.strip().lower() for entry in no_proxy.split(',') if entry.strip())
    bad = bad_no_proxy_entries(entries)
    if bad:
        _log.error('NO_PROXY entries %s are malformed: they send nothing direct', ', '.join(bad))
    by_name = (environ.get(PROXY_RESOLVES) or '').strip().lower() in ('1', 'true', 'yes', 'on')

    # As requests reads one: a value with no scheme is an http proxy. One that
    # does not parse (an unclosed IPv6 bracket) is a proxy the relays cannot
    # use, never a crash at the start: named by its variable, never its value,
    # which may hold the proxy's credentials
    try:
        parts = urlsplit(value if '://' in value else f'http://{value}')
    except ValueError:
        problem = f'the proxy in {variable} is not a URL that parses'
        _log.error('%s: the egress proxy refuses every request that proxy would carry', problem)
        return UpstreamProxy(
            variable=variable.upper(),
            scheme='http',
            host='',
            port=80,
            no_proxy=entries,
            by_name=by_name,
            problem=problem,
        )
    scheme = parts.scheme.lower()
    # A port the URL names but no proxy listens on (99999, 0, letters) is
    # refused, never read as the scheme's default: that is another endpoint
    try:
        port = parts.port
        bad_port = port == 0
    except ValueError:
        port, bad_port = None, True
    host = parts.hostname or ''
    problem = None
    if scheme not in SUPPORTED:
        problem = f'the proxy in {variable} is {scheme}, which is not supported'
    elif not host:
        problem = f'the proxy in {variable} names no host'
    elif bad_port:
        problem = f'the proxy in {variable} names a port that is not 1 to 65535'
    authorization = None
    if parts.username is not None:
        user = f'{unquote(parts.username)}:{unquote(parts.password or "")}'
        authorization = 'Basic ' + base64.b64encode(user.encode('utf-8')).decode('ascii')
    proxy = UpstreamProxy(
        variable=variable.upper(),
        scheme=scheme,
        host=host,
        port=port or (443 if scheme == 'https' else 80),
        authorization=authorization,
        no_proxy=entries,
        by_name=by_name,
        problem=problem,
    )
    if problem is not None:
        _log.error('%s: the egress proxy refuses every request that proxy would carry', problem)
    return proxy


def _entry_port(text: str) -> int:
    """A NO_PROXY entry's port: 1 to 65535 in digits, no leading zero (``0443`` is no port requests would match)."""
    if not text.isdigit() or text.startswith('0') or not 0 < int(text) < 65536:
        raise ValueError(f'{text!r} is not a port')
    return int(text)


def _split_entry(entry: str) -> Tuple[str, Optional[int]]:
    """
    A NO_PROXY entry's host and port: ``host:port``, ``[v6]:port``, ``[v6]``, or a bare host or address.

    A bare IPv6 address is never split: ``2001:db8::1:443`` is that address, not
    ``2001:db8::1`` on port 443 (bracket it for a port).

    Raises:
        ValueError: A malformed entry (``host:``, ``host:0443``, ``[v6]x``):
            it matches nothing, so its destination goes through the proxy.
    """
    if entry.startswith('['):
        host, closed, rest = entry[1:].partition(']')
        if not closed or (rest and not rest.startswith(':')):
            raise ValueError(f'{entry!r} is not [address]:port')
        return host, _entry_port(rest[1:]) if rest else None
    if entry.count(':') == 1:
        host, _, port = entry.partition(':')
        return host, _entry_port(port)
    return entry, None


def bad_no_proxy_entries(entries: Sequence[str]) -> List[str]:
    """NO_PROXY's entries that match nothing for their form (a malformed port, a CIDR block that is none)."""
    bad = []
    for entry in entries:
        try:
            if entry == '*':
                continue
            if '/' in entry:
                ipaddress.ip_network(entry, strict=False)
            else:
                _split_entry(entry)
        except ValueError:
            bad.append(entry)
    return bad


def _unmapped(address: Optional[Any]) -> Optional[Any]:
    """An IPv4-mapped IPv6 address (``::ffff:10.0.0.5``) as the IPv4 address it carries; any other as it is."""
    if address is not None and address.version == 6 and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def bypasses(proxy: UpstreamProxy, host: str, port: int, address: Optional[Any] = None) -> bool:
    """
    Whether NO_PROXY sends a destination direct, read as requests reads it.

    Each comma-separated entry, case-insensitive: ``*`` bypasses everything;
    a CIDR block matches the checked address; an address matches itself; a
    name matches itself and every name under it (a leading dot changes
    nothing); ``host:port`` matches that port only.

    Args:
        proxy: The proxy.
        host: The provider's host, as its URL names it.
        port: Its port.
        address: The checked address it connects to, or None (a tunnel by name).

    Returns:
        True when the destination goes direct.
    """
    host = host.lower().rstrip('.')
    # an IPv4-mapped address is matched as the IPv4 address it is
    checked = _unmapped(ipaddress.ip_address(str(address)) if address is not None else None)
    for entry in proxy.no_proxy:
        if entry == '*':
            return True
        if '/' in entry:
            try:
                network = ipaddress.ip_network(entry, strict=False)
            except ValueError:
                continue
            if checked is not None and checked.version == network.version and checked in network:
                return True
            continue
        try:
            name, entry_port = _split_entry(entry)
        except ValueError:
            # a malformed entry matches nothing (logged at the start)
            continue
        if entry_port is not None and entry_port != port:
            continue
        try:
            literal = _unmapped(ipaddress.ip_address(name))
        except ValueError:
            literal = None
        if literal is not None:
            if literal == checked or name == host:
                return True
            continue
        name = name.lstrip('.').rstrip('.')
        if name and (host == name or host.endswith('.' + name)):
            return True
    return False


def through_proxy(proxy: Optional[UpstreamProxy], host: str, port: int, address: Optional[Any]) -> bool:
    """
    Whether a destination's connection goes through the operator's proxy.

    Args:
        proxy: The proxy, or None.
        host: The provider's host.
        port: Its port.
        address: The checked address, or None for a tunnel by name.

    Returns:
        True through the proxy; False direct (no proxy, a private or loopback
        address under :data:`PRIVATE_GOES_DIRECT`, or NO_PROXY).

    Raises:
        UpstreamProxyError: The proxy cannot be used (``problem``) and the
            destination would go through it: refused, never sent around it.
    """
    if proxy is None:
        return False
    if PRIVATE_GOES_DIRECT and address is not None and is_private(ipaddress.ip_address(str(address))):
        return False
    if bypasses(proxy, host, port, address):
        return False
    if proxy.problem is not None:
        raise UpstreamProxyError(proxy.problem)
    return True


def tunnels_by_name(proxy: UpstreamProxy, host: str, port: int, checked: Optional[Sequence[Any]]) -> bool:
    """
    Whether a name passed by :func:`~ai.egress.destination.check_proxy_name` is tunnelled by name (PROXY_RESOLVES).

    A name that resolves here goes direct when NO_PROXY names one of its
    addresses (a CIDR block or an address), as a resolved destination would,
    and so does one resolving here to a private or loopback address under
    :data:`PRIVATE_GOES_DIRECT` (each address then meets :func:`through_proxy`);
    a name only the proxy resolves meets NO_PROXY's names alone (already applied).

    Args:
        proxy: The proxy, its ``by_name`` on.
        host: The provider's host.
        port: Its port.
        checked: The addresses the name resolves to here, None when only the proxy resolves it.

    Returns:
        True to send CONNECT by name; False to resolve and connect as for any destination.
    """
    if not checked:
        return True
    if PRIVATE_GOES_DIRECT and any(is_private(ipaddress.ip_address(str(address))) for address in checked):
        return False
    return not any(bypasses(proxy, host, port, address) for address in checked)


def connect_request(proxy: UpstreamProxy, target: str, port: int) -> bytes:
    """
    The CONNECT request that opens a tunnel to a target: its address, or its name under :data:`PROXY_RESOLVES`.

    Args:
        proxy: The proxy (its credentials, when it has some).
        target: The checked address, or the provider's host.
        port: The provider's port.

    Returns:
        The request's bytes.
    """
    try:
        literal = ipaddress.ip_address(target)
    except ValueError:
        literal = None
    if literal is not None:
        authority = f'[{literal}]:{port}' if literal.version == 6 else f'{literal}:{port}'
    elif not target.isascii():
        # a name is sent in the one form it was checked in (destination.host_name), never encoded here
        raise UpstreamProxyError(f'the tunnel names a host that is not ASCII: {target!r}')
    else:
        authority = f'{target}:{port}'
    lines = [f'CONNECT {authority} HTTP/1.1', f'Host: {authority}']
    if proxy.authorization:
        lines.append(f'Proxy-Authorization: {proxy.authorization}')
    return ('\r\n'.join(lines) + '\r\n\r\n').encode('ascii')


def tunnel_answer(proxy: UpstreamProxy, answer: bytes) -> None:
    """
    Judge a proxy's whole answer to CONNECT (its header, up to the blank line).

    Raises:
        TunnelRefused: Not a ``2xx``: the proxy refused the tunnel, its
            status named with its standard phrase (the proxy's own reason
            phrase is never repeated: the words reach the engine, and the
            proxy chooses them).
        UpstreamProxyError: An answer that is not HTTP.
    """
    line = answer.split(b'\r\n', 1)[0].decode('latin-1', 'replace')
    version, _, rest = line.partition(' ')
    code = rest.partition(' ')[0]
    # RFC 9112's status line: HTTP/DIGIT.DIGIT, then exactly three ASCII digits
    # (``20`` or ``2000`` is no status, and ``isdigit`` alone took a superscript digit)
    if not _VERSION.fullmatch(version) or not _STATUS.fullmatch(code):
        raise UpstreamProxyError(f'the proxy at {proxy.display} answered the tunnel with no HTTP status')
    if not code.startswith('2'):
        # A status this module knows is named in its standard words; any other by its number alone
        try:
            phrase = HTTPStatus(int(code)).phrase
        except ValueError:
            phrase = ''
        raise TunnelRefused(f'the proxy at {proxy.display} refused the tunnel: {code} {phrase}'.rstrip(), int(code))


def _proxy_context(roots: OperatorRoots) -> ssl.SSLContext:
    """The TLS context an ``https://`` proxy is reached with: the usual roots and the operator's bundle."""
    return http_context(roots)


async def open_proxy(
    proxy: UpstreamProxy, timeout: Optional[float], roots: OperatorRoots
) -> Tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """
    A connection to the operator's proxy itself, TLS for an ``https://`` one.

    Args:
        proxy: The proxy.
        timeout: The connect timeout.
        roots: The operator's bundles, for an ``https://`` proxy.

    Raises:
        UpstreamProxyError: The proxy did not answer, or its certificate is not trusted.
    """
    secure = proxy.scheme == 'https'
    try:
        return await asyncio.wait_for(
            asyncio.open_connection(
                proxy.host,
                proxy.port,
                ssl=_proxy_context(roots) if secure else None,
                server_hostname=proxy.host if secure else None,
                limit=MAX_ANSWER,
            ),
            timeout,
        )
    except ssl.SSLCertVerificationError:
        raise UpstreamProxyError(f'the proxy at {proxy.display} has a certificate that is not trusted') from None
    except (OSError, asyncio.TimeoutError):
        raise UpstreamProxyError(f'the proxy at {proxy.display} did not answer') from None


def forward_request(proxy: UpstreamProxy, head: bytes, target: str, port: int) -> bytes:
    """
    A plain-HTTP request rewritten for the operator's proxy: absolute form, to the checked address, with its credentials.

    The request line names the target (the checked address, or the host
    under :data:`PROXY_RESOLVES`), so the proxy connects where the check
    let it, never to the name again; the ``Host`` header still names the
    site. The proxy's ``Proxy-Authorization`` is added (never sent upstream
    by the proxy).

    Args:
        proxy: The proxy.
        head: The request head in origin form (``METHOD /path HTTP/1.x``, its
            headers, the blank line), as the listener rewrote it.
        target: The checked address, or the provider's host by name.
        port: The provider's port.

    Returns:
        The head to send to the proxy.
    """
    lines = head.decode('latin-1').split('\r\n')
    method, path, version = lines[0].split(' ', 2)
    try:
        literal = ipaddress.ip_address(target)
    except ValueError:
        literal = None
    host = f'[{literal}]' if literal is not None and literal.version == 6 else target
    authority = host if port == 80 else f'{host}:{port}'
    out = [f'{method} http://{authority}{path} {version}', *lines[1:]]
    if proxy.authorization:
        # before the blank line that ends the head
        out.insert(len(out) - 2, f'Proxy-Authorization: {proxy.authorization}')
    return '\r\n'.join(out).encode('latin-1')


async def tunnel_streams(
    proxy: UpstreamProxy, target: str, port: int, timeout: Optional[float], roots: OperatorRoots
) -> Tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """
    A tunnel through the proxy, as asyncio streams (the gRPC relay's), ready for TLS to the provider.

    Args:
        proxy: The proxy.
        target: The checked address, or the provider's host under :data:`PROXY_RESOLVES`.
        port: The provider's port.
        timeout: The connect timeout, one deadline for the whole tunnel: the
            connection to the proxy, the CONNECT's write and the answer's read
            get what is left of it, never the whole again.
        roots: The operator's bundles, for an ``https://`` proxy.

    Raises:
        UpstreamProxyError: The proxy did not answer, its certificate is not
            trusted, or it refused the tunnel. The connection to the proxy is
            closed on every way out but a tunnel returned, a cancellation
            included (the caller never received it, so could not close it).
    """
    loop = asyncio.get_running_loop()
    deadline = None if timeout is None else loop.time() + timeout

    def left() -> Optional[float]:
        # What is left of the one timeout; none left is the proxy not answering
        if deadline is None:
            return None
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise UpstreamProxyError(f'the proxy at {proxy.display} did not answer the tunnel')
        return remaining

    reader, writer = await open_proxy(proxy, timeout, roots)
    opened = False
    try:
        writer.write(connect_request(proxy, target, port))
        await asyncio.wait_for(writer.drain(), left())
        answer = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), left())
        tunnel_answer(proxy, answer)
        # Bytes after the answer's head came from the proxy, not the provider: fed
        # to the TLS handshake or HTTP/2's preface they would pass as the
        # provider's (a plain-http upstream has no TLS to catch them), so the
        # tunnel is refused, as tunnel_httpcore refuses it
        if buffered(reader):
            raise UpstreamProxyError(f'the proxy at {proxy.display} sent data before the tunnel opened')
        opened = True
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, OSError) as error:
        if isinstance(error, UpstreamProxyError):
            raise
        raise UpstreamProxyError(f'the proxy at {proxy.display} did not answer the tunnel') from None
    finally:
        if not opened:
            writer.close()
    return reader, writer


async def tunnel_httpcore(
    proxy: UpstreamProxy,
    backend: httpcore.AsyncNetworkBackend,
    target: str,
    port: int,
    timeout: Optional[float],
    roots: OperatorRoots,
    socket_options: Optional[Sequence[Any]] = None,
) -> httpcore.AsyncNetworkStream:
    """
    A tunnel through the proxy, as an httpcore stream (the HTTP relay's): httpcore starts TLS to the provider on it.

    Args:
        proxy: The proxy.
        backend: The backend that opens the TCP connection to the proxy.
        target: The checked address, or the provider's host under :data:`PROXY_RESOLVES`.
        port: The provider's port.
        timeout: The connect timeout, one deadline for the whole tunnel: the
            connection to the proxy, its TLS, the CONNECT and each read of its
            answer get what is left of it, never the whole again.
        roots: The operator's bundles, for an ``https://`` proxy.
        socket_options: Options for the socket.

    Raises:
        ProxyTunnelTimeout: The proxy was silent until the timeout ran out
            (its connection, its TLS handshake, the CONNECT or its answer):
            a timeout, as a direct connection's is.
        ProxyTunnelError: Any other cause, named (the relay names it through
            ``unreachable_cause``): a proxy that refused the connection or the
            tunnel, closed it, or is not trusted. The stream to the proxy is
            closed on every way out but a tunnel returned, a cancellation
            included (the connection pool never received it, so could not).
    """
    deadline = None if timeout is None else time.monotonic() + timeout

    def left() -> Optional[float]:
        # What is left of the one timeout; none left is the proxy silent past it
        if deadline is None:
            return None
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ProxyTunnelTimeout(f'the proxy at {proxy.display} did not answer the tunnel')
        return remaining

    try:
        stream = await backend.connect_tcp(proxy.host, proxy.port, timeout=left(), socket_options=socket_options)
    except httpcore.ConnectTimeout:
        raise ProxyTunnelTimeout(f'the proxy at {proxy.display} did not answer') from None
    except (httpcore.ConnectError, OSError):
        raise ProxyTunnelError(f'the proxy at {proxy.display} did not answer') from None
    try:
        if proxy.scheme == 'https':
            handshake = left()
            try:
                stream = await stream.start_tls(_proxy_context(roots), server_hostname=proxy.host, timeout=handshake)
            except httpcore.ConnectTimeout:
                raise ProxyTunnelTimeout(f'the proxy at {proxy.display} did not answer the tunnel') from None
            except Exception as error:  # noqa: BLE001 - its cause named below
                trusted = 'certificate verify failed' not in str(error).lower()
                cause = 'refused its TLS handshake' if trusted else 'has a certificate that is not trusted'
                raise UpstreamProxyError(f'the proxy at {proxy.display} {cause}') from None
        await stream.write(connect_request(proxy, target, port), timeout=left())
        answer = b''
        while b'\r\n\r\n' not in answer:
            chunk = await stream.read(4096, timeout=left())
            if not chunk or len(answer) + len(chunk) > MAX_ANSWER:
                raise UpstreamProxyError(f'the proxy at {proxy.display} did not answer the tunnel')
            answer += chunk
        head, _, rest = answer.partition(b'\r\n\r\n')
        tunnel_answer(proxy, head + b'\r\n\r\n')
        if rest:
            raise UpstreamProxyError(f'the proxy at {proxy.display} sent data before the tunnel opened')
    except UpstreamProxyError as error:
        await _close(stream)
        raise ProxyTunnelError(str(error), error.status if isinstance(error, TunnelRefused) else None) from None
    except (httpcore.ReadTimeout, httpcore.WriteTimeout):
        await _close(stream)
        raise ProxyTunnelTimeout(f'the proxy at {proxy.display} did not answer the tunnel') from None
    except (httpcore.ReadError, httpcore.WriteError):
        await _close(stream)
        raise ProxyTunnelError(f'the proxy at {proxy.display} did not answer the tunnel') from None
    except BaseException:
        # A ProxyTunnelTimeout from left(), or a cancellation (the request
        # cancelled while the proxy had not answered): closed here, then the
        # same exception goes on. The close is shielded: inside a cancelled
        # AnyIO scope its own await would be cancelled too, before the
        # transport was aborted, leaving the socket to the proxy open
        with anyio.CancelScope(shield=True):
            await _close(stream)
        raise
    return stream


async def _close(stream: httpcore.AsyncNetworkStream) -> None:
    """Close a stream on the way out of a failed tunnel: an error closing it is never the one reported."""
    try:
        await stream.aclose()
    except Exception:  # noqa: BLE001 - the tunnel's own failure is the one raised
        pass
