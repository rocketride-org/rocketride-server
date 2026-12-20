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

"""
A connection's origin: the only place a node may send that connection's key.

A connection whose server is named by a URL (an HTTP API, an MCP server, a Git server) is held by the server and
handed to the node; the node attaches its key to a request itself. Before it does, the request's URL must be one the
connection names: :meth:`ConnectionOrigin.require` checks it, and refuses before anything is sent.

The rule, for the connection's URL and for every request URL alike:

- **The same scheme**, ``http`` or ``https``, as the connection's URL names it: a key saved for an https server is
  never sent over plain http, and one saved for an http server is sent over http only.
- A user name or password written before the host (``user:password@``) is not part of the origin: it is neither
  compared nor shown, and the origin's URL (:attr:`ConnectionOrigin.url`) leaves it out.
- **No backslash, space or control character anywhere**, read on the text as given: in
  ``https://evil.example\\@host`` urlsplit reads one host and requests connects to another, and urlsplit drops
  or strips a tab, a line break or a space that the HTTP client is still handed.
- **The same host, exactly.** Compared as DNS names: lower-cased, a non-ASCII name IDNA-encoded the way the HTTP
  clients encode it (IDNA 2008 with the UTS 46 mapping, so ``faß.de`` is ``xn--fa-hia.de``, never ``fass.de``, and a
  look-alike in another script, ``аpi.example.com`` with a Cyrillic ``а``, is ``xn--pi-...`` and a different host),
  and one trailing dot removed (``api.example.com.`` is the same DNS name as ``api.example.com``). A subdomain is
  another host. A host
  with a ``%`` (an IPv6 zone, or a percent-encoded name) is refused; an IP literal is compared as an address.
- **The same port**, the scheme's own (443 for https, 80 for http) when none is written. Port 0 is refused on
  either side: it names no server.
- **Under the connection's path**, segment by segment: the connection ``https://api.example.com/v2`` takes
  ``/v2`` and ``/v2/users``, never ``/v20`` or ``/``. A path with a dot segment (``.``, ``..``), a percent-encoded
  ``/`` or ``\\``, or a backslash is refused on either side, so no path can climb out of the prefix after the check.
  The path is compared as written, which is what the HTTP clients send (they neither collapse repeated slashes nor
  decode ``%2F``): an empty segment counts, so ``/tenant//private`` is not under ``/tenant/private``, while
  ``/tenant/private//data`` is (the server receives it under that prefix). One trailing slash names the same path.
- The connection's own URL takes no query or fragment; a request's query is its own business.

What this checks is the URL's name, not the address it resolves to. What a node actually connects to is the node's
client's rule, and this module does not change it:

- **The HTTP request tool** resolves the name once, refuses any non-public address (private, loopback, link-local,
  reserved: ``pinned_http.resolve_public_addresses``) and connects only to the addresses it validated
  (``pinned_session``), so a connection whose host resolves to a private or link-local address is refused there, as
  every call of that tool is today, and a second DNS answer cannot move the connection.
- **The MCP client and Git** connect to whatever the name resolves to, private networks included, as they do today
  with a key in the node's own settings: a connection is the owner's chosen server, and an MCP or Git server on an
  internal network is a normal one. A name the owner gave the connection that later resolves elsewhere is that
  name's own DNS, outside what a node can check; the key still goes to that name only, never to a host a tool call
  or a server's reply names.

No engine imports: safe to load standalone in node unit tests.
"""

from __future__ import annotations

import ipaddress
import unicodedata
from typing import Any, Tuple
from urllib.parse import SplitResult, urlsplit

# Not declared on its own: requests and httpx (both in ai's requirements) depend on it, and it is their encoder
import idna

__all__ = ['ConnectionOrigin', 'ConnectionOriginError', 'endpoint_identity']

#: The port each scheme a connection may name is reached on when its URL writes none
_DEFAULT_PORTS = {'https': 443, 'http': 80}


class ConnectionOriginError(ValueError):
    """A URL a connection's key may not be sent to, or a connection URL that names no origin. Never quotes a secret."""


def _parts(url: object, what: str) -> SplitResult:
    """The URL split, refused when it is no http or https URL with a host."""
    if not isinstance(url, str) or not url.strip():
        raise ConnectionOriginError(f'{what} is not a URL')
    # Read on the raw text, before urlsplit, which drops a tab, a carriage return and a line feed anywhere and
    # strips a leading or trailing space: what the HTTP client is handed is the text as given. requests
    # percent-encodes such a character inside the authority and httpx refuses it; neither may be a key's address
    # A control character is any of Unicode's (category Cc: U+0000 to U+001F, DEL, and U+0080 to U+009F), as
    # Git's own check of a remote refuses them
    if any(ch.isspace() or unicodedata.category(ch) == 'Cc' for ch in url):
        raise ConnectionOriginError(f'{what} holds a space, a tab, a line break or a control character')
    # urlsplit and httpx read the host of https://evil.example\@host after the @, while requests (urllib3) ends
    # the authority at the backslash and connects to evil.example: a backslash is refused wherever it stands
    if '\\' in url:
        raise ConnectionOriginError(f'{what} holds a backslash')
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 - parsed here so a bad port is refused now, not at the first request
    except ValueError:
        raise ConnectionOriginError(f'{what} is not a valid URL') from None
    if parts.scheme.lower() not in _DEFAULT_PORTS:
        raise ConnectionOriginError(f'{what} must be an http or https URL')
    if not parts.hostname:
        raise ConnectionOriginError(f'{what} names no host')
    # Port 0 names no server (nothing listens on it), and a falsy port must never read as "no port written", where
    # the scheme's port applies: refused here on both sides, so https://host and https://host:0 can never be taken
    # for each other
    if parts.port == 0:
        raise ConnectionOriginError(f'{what} names port 0, which no server listens on')
    return parts


def _port(parts: SplitResult) -> int:
    """The port written, or the scheme's own when none is; compared with ``is None`` so no written port is none."""
    return _DEFAULT_PORTS[parts.scheme.lower()] if parts.port is None else parts.port


def _host(parts: SplitResult, what: str) -> str:
    """The host as the HTTP clients send it: lower-cased, IDNA-encoded, one trailing dot removed; an IP as its address."""
    host = parts.hostname or ''
    if '%' in host:
        raise ConnectionOriginError(f'{what} has a host this check cannot compare')
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass
    if host.endswith('.'):
        host = host[:-1]
    if not host or '..' in host or host.startswith('.') or host.endswith('.'):
        raise ConnectionOriginError(f'{what} has an empty host label')
    # The name compared must be the name the HTTP client puts on the wire. requests, urllib3 and httpx all send an
    # ASCII host as written, lower-cased, and encode any other host with the idna package (IDNA 2008 with the UTS 46
    # mapping: requests calls idna.encode(host, uts46=True)). Python's own 'idna' codec is IDNA 2003, which maps 'ß'
    # to 'ss': it would make faß.de the host fass.de, so the check would admit another server and refuse the
    # connection's own. A host the idna package cannot encode is one no client sends to, and is refused.
    if host.isascii():
        return host.lower()
    try:
        return idna.encode(host, uts46=True).decode('ascii').lower()
    except (idna.IDNAError, UnicodeError):
        raise ConnectionOriginError(f'{what} has a host that is not a valid DNS name') from None


def _segments(path: str, what: str) -> Tuple[str, ...]:
    """The path's segments, refused when one could climb out of a prefix after the check."""
    lowered = path.lower()
    if '\\' in path or '%2f' in lowered or '%5c' in lowered:
        raise ConnectionOriginError(f'{what} has a path with an encoded slash or a backslash')
    # The comparison is on the raw path, which is what requests and httpx send: neither collapses repeated slashes
    # nor decodes %2F. So an empty segment inside the path is kept, because the server receives it and may route
    # /tenant//private apart from /tenant/private. Only the leading empty segment (the path's opening '/') and one
    # trailing empty segment (a trailing slash, which names the same prefix) are dropped.
    pieces = path.split('/')
    if pieces[0] == '':
        pieces = pieces[1:]
    if pieces and pieces[-1] == '':
        pieces = pieces[:-1]
    segments = tuple(pieces)
    if any(segment in ('.', '..') or segment.lower() in ('%2e', '%2e%2e', '.%2e', '%2e.') for segment in segments):
        raise ConnectionOriginError(f'{what} has a path with a dot segment')
    return segments


class ConnectionOrigin:
    """
    The scheme, host, port and path prefix a connection's URL names; :meth:`require` holds a request URL to them.

    Build it with :meth:`of` from the connection's URL field when the node fetches the connection, keep it on the
    IGlobal beside the credential, and call :meth:`require` on every URL the key would travel to, before attaching
    the key.
    """

    __slots__ = ('scheme', 'host', 'port', 'prefix')

    def __init__(self, scheme: str, host: str, port: int, prefix: Tuple[str, ...]) -> None:
        """Hold one origin; use :meth:`of` to build it from a URL."""
        self.scheme = scheme
        self.host = host
        self.port = port
        self.prefix = prefix

    @classmethod
    def of(cls, url: object) -> 'ConnectionOrigin':
        """
        The origin a connection's URL names.

        Args:
            url: The connection's URL field: http or https, a host, an optional port and path, no query or
                fragment. A user name or password before the host is accepted and left out of the origin.

        Returns:
            The origin.

        Raises:
            ConnectionOriginError: The URL names no http or https origin, carries a query or a fragment, or a
                path that could climb out of itself.
        """
        what = "The connection's URL"
        parts = _parts(url, what)
        if parts.query or parts.fragment:
            raise ConnectionOriginError(f'{what} must not carry a query or a fragment')
        return cls(parts.scheme.lower(), _host(parts, what), _port(parts), _segments(parts.path, what))

    @property
    def url(self) -> str:
        """The origin as a URL, for messages and a client's base URL (an IPv6 host bracketed, no login)."""
        host = f'[{self.host}]' if ':' in self.host else self.host
        port = '' if self.port == _DEFAULT_PORTS[self.scheme] else f':{self.port}'
        path = ''.join(f'/{segment}' for segment in self.prefix)
        if self.prefix and self.prefix[-1] == '':
            # Parsing drops one trailing slash, so a prefix ending in an empty segment is written with one more
            path += '/'
        return f'{self.scheme}://{host}{port}{path}'

    def admits(self, url: object) -> bool:
        """Whether :meth:`require` would let ``url`` carry the key."""
        try:
            self.require(url)
        except ConnectionOriginError:
            return False
        return True

    def require(self, url: object, what: str = 'The request URL') -> None:
        """
        Refuse ``url`` unless the connection's key may travel to it: the same scheme, host and port, under the path.

        Args:
            url: The URL the key would be sent to (after every path and query parameter is applied).
            what: How a refusal names the URL.

        Raises:
            ConnectionOriginError: The URL is not the connection's; nothing may be sent with the key.
        """
        parts = _parts(url, what)
        host = _host(parts, what)
        port = _port(parts)
        if parts.scheme.lower() != self.scheme or host != self.host or port != self.port:
            raise ConnectionOriginError(f"{what} is not on the connection's server ({self.url}); the key is not sent")
        segments = _segments(parts.path, what)
        if segments[: len(self.prefix)] != self.prefix:
            raise ConnectionOriginError(f"{what} is outside the connection's path ({self.url}); the key is not sent")

    def __eq__(self, other: object) -> bool:
        """Origins are equal when scheme, host, port and prefix are."""
        if not isinstance(other, ConnectionOrigin):
            return NotImplemented
        return (self.scheme, self.host, self.port, self.prefix) == (
            other.scheme,
            other.host,
            other.port,
            other.prefix,
        )

    def __hash__(self) -> int:
        """Hash of scheme, host, port and prefix."""
        return hash((self.scheme, self.host, self.port, self.prefix))

    def __repr__(self) -> str:
        """The origin's URL."""
        return f'ConnectionOrigin({self.url!r})'


def endpoint_identity(url: str, default: str = '', *, default_scheme: str = '') -> tuple[Any, ...]:
    """
    Normalized URL endpoint identity for comparing two spellings of the same endpoint.

    Lowercases scheme and host, drops the default port (443 for https, 80 for http), and strips trailing
    slashes from the path. When ``url`` is blank, ``default`` is used. When ``default_scheme`` is given
    (for example ``'https'``) and the URL has no ``scheme://``, that scheme is prepended before splitting.
    """
    raw = (url or '').strip() or default.strip()
    if default_scheme and raw and '://' not in raw:
        raw = f'{default_scheme}://{raw}'
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        return (raw,)
    scheme = parts.scheme.lower()
    if port == _DEFAULT_PORTS.get(scheme):
        port = None
    return (scheme, (parts.hostname or '').lower(), port, parts.path.rstrip('/'))
