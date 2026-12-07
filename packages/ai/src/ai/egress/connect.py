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
Open egress: CONNECT tunnels to public hosts, with no key (egress proxy plan §6.4).

rocketlib's own open-egress client reaches the web through this listener,
naming it from the task file's ``egress`` section. Pointing an engine's
``HTTPS_PROXY`` here too, so a library that ignores rocketlib comes through
it, is E8's step (R77), not built: until then an engine inherits the
server's own proxy variables (the child-env allowlist, R371). A tunnel
carries TLS end to end: the proxy never sees inside it, adds no
key and reads no body. What it does decide:

- **Who asks.** A request with a label (``Proxy-Authorization: Bearer
  <label>``) and the engine's proof (``x-rr-engine``, or the connection's
  address under docker and k8s), inside a request of the label's control
  (``x-rr-binding``, R396), is the label's control asking, and the org's
  policy applies (``public``, ``allowlist`` or ``off``). A request without
  either comes from a library that ignored rocketlib: it reaches only the
  platform hosts (PyPI and its file host for ``depends``, the Hugging Face hub).
  A label whose node holds a connection of a type that lists ``connect``
  reaches that type's hosts only, resolved with the connection's own fields
  (:class:`TypeConnectPolicy`, R295).
- **Where to.** The destination check (:mod:`ai.egress.destination`): the
  proxy resolves the name itself, refuses anything that is not a public
  address, and connects to an address it resolved, never to the name again.

A plain-HTTP request in absolute form (what a client sends through
``HTTP_PROXY`` for an ``http://`` URL) passes the same checks and is forwarded
once, rewritten to origin form without the proxy's own headers and with
``Connection: close``; the client's connection ends with the response, so it
cannot be reused for another host. An ``https://`` URL goes through CONNECT.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
from dataclasses import dataclass
from typing import Awaitable, Callable, Iterable, List, Optional, Protocol, Tuple, Union
from urllib.parse import urlsplit

from .credential_types import CredentialType
from .destination import DestinationRefused, IPAddress, check_proxy_name, resolve_destination
from .identity import CONNECT_CARRIER, EngineRef, Identity, IdentityError
from .label import BINDING_HEADER, Label, LabelError, parse_binding, parse_label
from .trust import OperatorRoots
from .upstream_proxy import (
    ADDRESS_REFUSALS,
    TunnelRefused,
    UpstreamProxy,
    UpstreamProxyError,
    bypasses,
    forward_request,
    open_proxy,
    through_proxy,
    tunnel_streams,
    tunnels_by_name,
)

_log = logging.getLogger(__name__)


def _loggable(value: object) -> str:
    """
    A value from the request as one operator log line can carry it: every control character escaped.

    A CONNECT host is split from the request line on ``\\r\\n`` only, so a bare
    newline (or an escape sequence) can ride in it; written as is, it would
    start a log line the caller wrote.

    Args:
        value: The value (a host, a refusal naming one).

    Returns:
        Its text, each unprintable character written as its escape (``\\n``, ``\\x1b``).
    """
    return ''.join(c if c.isprintable() else c.encode('unicode_escape').decode('ascii') for c in str(value))


#: The longest request head the listener reads before giving up, in bytes.
MAX_HEAD = 16 * 1024

#: Seconds to wait for the request head, and for the upstream connection.
HEAD_TIMEOUT = 10.0
CONNECT_TIMEOUT = 10.0

#: Seconds a plain-HTTP request's destination may send nothing, once the
#: request has been sent whole, before both sides are closed: the HTTP relay's
#: default read timeout (ai.connections.upstream.DEFAULT_TIMEOUT).
RESPONSE_IDLE_TIMEOUT = 300.0

#: Bytes read per step while relaying a tunnel.
_CHUNK = 64 * 1024

#: The hosts reachable with no label: PyPI and its file host for ``depends``,
#: the Hugging Face hub and its download hosts. A leading dot matches the name
#: itself and every name under it.
PLATFORM_HOSTS = ('pypi.org', 'files.pythonhosted.org', '.huggingface.co', '.hf.co')

#: ``(host, port) -> addresses to connect to``; refuses with DestinationRefused.
Checker = Callable[[str, int], Awaitable[List[IPAddress]]]


class EgressPolicy(Protocol):
    """Whether a control (or nobody) may open a tunnel to a host."""

    async def refusal(self, engine: Optional[EngineRef], label: Optional[Label], host: str, port: int) -> Optional[str]:
        """
        Why a tunnel is refused, or None when it may open.

        Args:
            engine: The calling engine, or None for a request with no proof.
            label: The label asking, or None for a request with no label.
            host: The destination's name, lowercased.
            port: The destination's port.

        Returns:
            A sentence for the user, or None.
        """
        ...


def host_matches(host: str, patterns: Iterable[str]) -> bool:
    """
    Whether a host is one of the patterns (``name`` exactly, or ``.name`` for it and every name under it).

    Args:
        host: The destination's name, lowercased.
        patterns: The patterns.

    Returns:
        True on a match.
    """
    for pattern in patterns:
        if pattern.startswith('.'):
            if host == pattern[1:] or host.endswith(pattern):
                return True
        elif host == pattern:
            return True
    return False


@dataclass
class DefaultPolicy:
    """
    The policy before E8 wires each org's own: platform hosts with no label, everywhere with one.

    Attributes:
        platform_hosts: What a request with no label may reach.
    """

    platform_hosts: Tuple[str, ...] = PLATFORM_HOSTS

    async def refusal(self, engine: Optional[EngineRef], label: Optional[Label], host: str, port: int) -> Optional[str]:
        """
        Refuse a request with no label unless it goes to a platform host.

        Args:
            engine: The calling engine, or None.
            label: The label asking, or None.
            host: The destination's name, lowercased.
            port: The destination's port.

        Returns:
            A sentence for the user, or None.
        """
        if label is None and not host_matches(host, self.platform_hosts):
            return f'{host} is reachable only through rocketlib (self.server.http), not a bare library call'
        return None


#: The one port a tunnel to a type's ``connect`` host opens on: TLS, end to end.
CONNECT_HOST_PORT = 443

#: The refusals of a grant that say only "this label holds no connection of that type", so the next
#: type is asked: the control has no such account (``no_account``), or it is another type's
#: (``wrong_provider``). Any other refusal ends the lookup (fail closed).
_NOT_THIS_TYPE = frozenset({'no_account', 'wrong_provider'})


class TypeConnectPolicy:
    """
    Open egress bound to a connection type's own hosts (R295): what a type's ``connect`` lists, and nothing else.

    A node that reaches a provider's second host with no key (SharePoint's
    pre-authenticated ``@microsoft.graph.downloadUrl`` and upload-session
    ``uploadUrl``, OneDrive's ``*.files.1drv.com``) opens a labelled tunnel
    for it. Under :class:`DefaultPolicy` that label reaches any public host;
    here, when the label's node holds a connection of a type that lists
    ``connect``, the tunnel reaches only those patterns, resolved with that
    connection's fields (``$tenant.sharepoint.com`` for its own tenant), on
    port 443. A request with no label, and a label whose node holds no such
    connection, are judged by the fallback, unchanged (E8 replaces the latter
    per org).

    The label's connection is found by asking the identity for its grant of
    each type that lists ``connect``: a node takes one credential type, so at
    most one answers, and a refusal saying it holds none of that type asks
    the next. Any other refusal (the keyring unavailable, a scope beyond the
    connection, the control released) refuses the tunnel with its words:
    fail closed, never open egress for a label whose connection could not be
    read.
    """

    def __init__(
        self, identity: Identity, types: Iterable[CredentialType], fallback: Optional[EgressPolicy] = None
    ) -> None:
        """
        Args:
            identity: Answers a label's grant of a type (the listener's own identity, cached).
            types: The credential types, iterated afresh at each labelled request (the
                engine's table, ``credential_types()``, which fills as the engine answers;
                or a tuple), never a one-shot iterator. Those that list ``connect`` are asked.
            fallback: The policy for a request with no label, and for a label whose node
                holds no connection of a type that lists ``connect``; :class:`DefaultPolicy`
                when None.
        """
        self._identity = identity
        self._types = types
        self._fallback: EgressPolicy = fallback if fallback is not None else DefaultPolicy()

    async def refusal(self, engine: Optional[EngineRef], label: Optional[Label], host: str, port: int) -> Optional[str]:
        """
        Refuse a labelled tunnel its connection's type does not list, else ask the fallback.

        Args:
            engine: The calling engine, or None for a request with no proof.
            label: The label asking, or None for a request with no label.
            host: The destination's name, lowercased.
            port: The destination's port.

        Returns:
            A sentence for the user, naming the type and never a field's value; or None.
        """
        # Step 1: no label, nothing to bind: the fallback's platform hosts
        if label is None:
            return await self._fallback.refusal(engine, label, host, port)
        # A label always comes with the engine that holds it (the listener checks both); one
        # without could have no grant read, so it is refused rather than let anywhere
        if engine is None:
            return 'A labelled tunnel names no engine, so its connection cannot be read'

        # Step 2: the label's connection among the types that list hosts; one at most answers
        for ctype in self._types:
            if not ctype.connect_hosts:
                continue
            try:
                grant = await self._identity.grant(engine, label, ctype.name)
            except IdentityError as error:
                if error.code in _NOT_THIS_TYPE:
                    continue
                return str(error)
            if grant is None:
                continue

            # Step 3: that type's hosts only, resolved with the connection's own fields, on 443
            if port != CONNECT_HOST_PORT:
                return f'A {ctype.name} connection opens a tunnel on port {CONNECT_HOST_PORT} only, not {port}'
            if any(pattern.matches(host, grant.value) for pattern in ctype.connect_hosts):
                return None
            return f'{host} is not a host a {ctype.name} connection may reach'

        # Step 4: no connection of a type that lists hosts: the fallback, as before R295
        return await self._fallback.refusal(engine, label, host, port)


def default_checker(extra_refused: Iterable[str] = ()) -> Checker:
    """
    The destination check run on the proxy's worker pool (name resolution blocks).

    Args:
        extra_refused: The cluster's pod and service ranges.

    Returns:
        The checker.
    """
    refused = tuple(extra_refused)

    async def check(host: str, port: int) -> List[IPAddress]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, lambda: resolve_destination(host, port, extra_refused=refused))

    return check


def _reply(status: int, reason: str, code: str = '', message: str = '', refusal: str = '') -> bytes:
    """
    A short HTTP reply on the raw stream: the proxy's own refusal, or the tunnel's 200.

    Args:
        status: The status.
        reason: The reason phrase.
        code: An error code for a refusal.
        message: A sentence for the user.
        refusal: A destination refusal's class as a stable code (R493), in the body's ``reason`` and the
            ``X-RR-Proxy-Reason`` header; empty for none.

    Returns:
        The bytes to write.
    """
    if status == 200:
        return b'HTTP/1.1 200 Connection Established\r\n\r\n'
    fields = {'error': code, 'message': message}
    extra = ''
    if refusal:
        fields['reason'] = refusal
        extra = f'X-RR-Proxy-Reason: {refusal}\r\n'
    body = json.dumps(fields).encode()
    head = (
        f'HTTP/1.1 {status} {reason}\r\n'
        f'Content-Type: application/json\r\nContent-Length: {len(body)}\r\n'
        f'X-RR-Proxy: refused\r\n{extra}Connection: close\r\n\r\n'
    )
    return head.encode('latin-1') + body


def _parse_head(head: bytes) -> Tuple[str, str, dict]:
    """
    The request line's method and target, and the headers (names lowercased).

    Args:
        head: The request head, without the final blank line.

    Returns:
        ``(method, target, headers)``.

    Raises:
        ValueError: The head is not an HTTP/1.x request, or a header name
            has whitespace before its colon (RFC 9112 5.1: a server rejects
            it with a 400; forwarded, a downstream could frame the body by a
            field this proxy read under another name, or not at all).
    """
    lines = head.decode('latin-1').split('\r\n')
    parts = lines[0].split(' ')
    if len(parts) != 3 or not parts[2].startswith('HTTP/1.'):
        raise ValueError('not an HTTP/1.x request line')
    headers = {}
    for line in lines[1:]:
        name, sep, value = line.partition(':')
        if not sep:
            raise ValueError('a header line without a colon')
        # Whitespace after the name only: a line starting with it is an
        # obs-fold, refused in a forwarded request by _body_framing
        if name[-1:] in (' ', '\t'):
            raise ValueError('a header name has whitespace before its colon')
        headers[name.strip().lower()] = value.strip()
    return parts[0], parts[1], headers


def _split_target(target: str) -> Tuple[str, int]:
    """
    A CONNECT target's host and port (``host:port``, ``[v6]:port``).

    Args:
        target: The request target.

    Returns:
        ``(host, port)``, the host lowercased and unbracketed.

    Raises:
        ValueError: No port, or a port out of range.
    """
    # An ASCII host only: a name's other spellings (a soft hyphen, fullwidth
    # letters) are what IDNA would turn into another name after the checks
    if not target.isascii():
        raise ValueError('a CONNECT target names an ASCII host')
    host, sep, port_text = target.rpartition(':')
    if not sep or not host or not port_text.isdigit():
        raise ValueError('a CONNECT target is host:port')
    port = int(port_text)
    if not 0 < port < 65536:
        raise ValueError('a port is 1 to 65535')
    if host.startswith('[') and host.endswith(']'):
        host = host[1:-1]
        ipaddress.IPv6Address(host)
    return host.lower(), port


#: Request headers never sent on to a plain-HTTP destination: the proxy's own,
#: and the hop-by-hop ones (the proxy sends its own ``Connection: close``).
_NOT_FORWARDED = frozenset(
    {
        'proxy-authorization',
        'proxy-connection',
        'connection',
        'keep-alive',
        'te',
        'upgrade',
        'x-rr-engine',
        BINDING_HEADER,
    }
)


def _is_literal(host: str) -> bool:
    """Whether a host is an address, not a name."""
    try:
        ipaddress.ip_address(host.strip('[]'))
    except ValueError:
        return False
    return True


def _forward_head(method: str, target: str, head: bytes) -> Tuple[str, int, bytes]:
    """
    A plain-HTTP request in absolute form, rewritten for its destination.

    Args:
        method: The request's method.
        target: The absolute-form target (``http://host[:port]/path?query``).
        head: The request head, without the final blank line.

    Returns:
        ``(host, port, head to send)``: the host lowercased, the head in origin
        form, without the proxy's own headers, with one ``Host`` taken from
        the target and ``Connection: close``.

    Raises:
        ValueError: Not an ``http://`` absolute-form target. An ``https://``
            destination goes through CONNECT, so its TLS stays end to end.
    """
    # Step 1: http:// only, with a host and a usable port (an explicit :0 is
    # refused, not read as the default)
    if not target.isascii():
        raise ValueError("A proxied request's URL names an ASCII host")
    url = urlsplit(target)
    if url.scheme.lower() != 'http' or not url.hostname:
        raise ValueError('A proxied request names an http:// URL; https goes through CONNECT')
    port = url.port if url.port is not None else 80
    if not 0 < port < 65536:
        raise ValueError('a port is 1 to 65535')

    # Step 2: the request line in origin form, the client's own HTTP version,
    # and the one Host the proxy sends: the target's host (bracketed when
    # IPv6) and its explicit port, never the URL's user information
    lines = head.decode('latin-1').split('\r\n')
    version = lines[0].rsplit(' ', 1)[1]
    path = (url.path or '/') + (f'?{url.query}' if url.query else '')
    authority = f'[{url.hostname}]' if ':' in url.hostname else url.hostname
    if url.port is not None:
        authority += f':{url.port}'
    out = [f'{method} {path} {version}', f'Host: {authority}']

    # Step 3: the client's headers less the proxy's own and every Host it
    # sent: the policy and the destination check judged the target's host, so
    # a Host naming another one would reach another site on the same address
    # (RFC 9112 §3.2.2)
    for line in lines[1:]:
        name = line.split(':', 1)[0].strip().lower()
        if name in _NOT_FORWARDED or name == 'host':
            continue
        out.append(line)
    out.append('Connection: close')
    return url.hostname.lower(), port, ('\r\n'.join(out) + '\r\n\r\n').encode('latin-1')


#: The longest chunk-size line of a chunked request body (its size in hex, any extensions).
_MAX_CHUNK_LINE = 4096

#: A chunk-size line, its CRLF taken off: 1 to 16 hex digits (the size, group 1), then
#: any extensions in visible ASCII, the first ``;`` after optional SP or HTAB (RFC 9112
#: 7.1.1's BWS). Never Python's int(text, 16) leniency (0x10, 1_0, +10), and never
#: whitespace around the size with no extension after it
_CHUNK_LINE = re.compile(rb'([0-9A-Fa-f]{1,16})(?:[ \t]*;[\x20-\x7e\t]*)?')


def _strict_line(line: bytes) -> None:
    """
    Refuse a line (its CRLF taken off) holding a bare CR or LF: a downstream that ends a line there frames another request.

    Raises:
        ValueError: The line holds one.
    """
    if b'\r' in line or b'\n' in line:
        raise ValueError('A request line or header holds a bare CR or LF')


def _body_framing(head: bytes) -> Tuple[str, int]:
    """
    How a plain-HTTP request's body is framed, from its head: so exactly that body is forwarded, and nothing after it.

    Args:
        head: The request head, without the final blank line.

    Returns:
        ``('length', n)`` for ``Content-Length: n`` (0 with neither header),
        ``('chunked', 0)`` for ``Transfer-Encoding: chunked``.

    Raises:
        ValueError: Both headers (RFC 9112 6.3: a request smuggling's
            shape; a Transfer-Encoding with an empty value counts), a coding
            other than chunked alone (an empty value is none), or a
            Content-Length that is not one number.
    """
    lengths: List[str] = []
    codings: List[str] = []
    # The field's presence, apart from its codings: an empty Transfer-Encoding
    # beside a Content-Length is still both headers, and a downstream may frame
    # by either
    has_coding = False
    lines = head.split(b'\r\n')
    # Every line exactly as a strict downstream reads it: no bare CR or LF inside
    # one, and no obs-fold (a header continued on a line starting with SP or HTAB)
    for raw in lines:
        _strict_line(raw)
    if any(raw[:1] in (b' ', b'\t') for raw in lines[1:]):
        raise ValueError('A header continued on another line (obs-fold) is not forwarded')
    for line in head.decode('latin-1').split('\r\n')[1:]:
        name, _, value = line.partition(':')
        name = name.strip().lower()
        if name == 'content-length':
            lengths.extend(part.strip() for part in value.split(','))
        elif name == 'transfer-encoding':
            has_coding = True
            codings.extend(part.strip().lower() for part in value.split(',') if part.strip())
    if lengths and has_coding:
        raise ValueError('A request with both Content-Length and Transfer-Encoding is not forwarded')
    if has_coding:
        if codings != ['chunked']:
            raise ValueError('A request body is forwarded chunked or with a Content-Length, nothing else')
        return 'chunked', 0
    if not lengths:
        return 'length', 0
    if len(set(lengths)) != 1 or not lengths[0].isdigit():
        raise ValueError("A request's Content-Length is not one number")
    return 'length', int(lengths[0])


async def _forward_body(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, framing: Tuple[str, int]) -> None:
    """
    Send on exactly one request's body, as its head framed it; the engine's side is read no more.

    A second request pipelined after it (or bytes a disagreeing framing
    would read as one) never reaches the destination: through the
    operator's proxy it would be routed by its own request line, unchecked;
    direct, its own Host could name another site on the checked address.
    A body that breaks off or breaks its framing (a chunk size that is not
    1 to 16 hex digits, a bare CR or LF in a line) closes the destination's
    side, so it never sees a partial request as whole. No FIN follows a
    whole body: the destination's side stays open for its response.

    Args:
        reader: The engine's connection, past the request head.
        writer: The destination's (or the operator's proxy's).
        framing: :func:`_body_framing`'s answer.
    """
    kind, length = framing
    try:
        if kind == 'length':
            left = length
            while left:
                chunk = await reader.read(min(_CHUNK, left))
                if not chunk:
                    raise asyncio.IncompleteReadError(b'', left)
                writer.write(chunk)
                await writer.drain()
                left -= len(chunk)
        else:
            while True:
                line = await reader.readuntil(b'\r\n')
                sized = _CHUNK_LINE.fullmatch(line[:-2]) if len(line) <= _MAX_CHUNK_LINE else None
                if sized is None:
                    raise ValueError('a chunk size line')
                # the size alone, apart from the extensions' grammar
                size = int(sized.group(1), 16)
                writer.write(line)
                if size == 0:
                    # the trailer section, up to its blank line, each line strict
                    # and drained: a destination that stops reading holds back
                    # the engine's side, never the relay's memory
                    while True:
                        trailer = await reader.readuntil(b'\r\n')
                        _strict_line(trailer[:-2])
                        if trailer[:1] in (b' ', b'\t'):
                            raise ValueError('a trailer continued on another line')
                        writer.write(trailer)
                        await writer.drain()
                        if trailer == b'\r\n':
                            break
                    break
                # the chunk's data in blocks of at most _CHUNK, each drained (a
                # size line may name up to 16 hex digits), then its own CRLF
                left = size
                while left:
                    block = await reader.read(min(_CHUNK, left))
                    if not block:
                        raise asyncio.IncompleteReadError(b'', left)
                    writer.write(block)
                    await writer.drain()
                    left -= len(block)
                if await reader.readexactly(2) != b'\r\n':
                    raise ValueError('a chunk ends with CRLF')
                writer.write(b'\r\n')
                await writer.drain()
        # No FIN after the body: nginx (proxy_ignore_client_abort off) and Squid
        # (half_closed_clients off) read one as the client gone and drop the
        # response. The engine's side is read no more; the destination's stays
        # open until its response ends (the handler closes it then)
        await writer.drain()
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError, ConnectionError, OSError):
        writer.close()


async def _pump(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, source: asyncio.StreamWriter) -> None:
    """
    Copy one direction of a tunnel until it ends, then half-close the other side.

    On an I/O failure (a reset, a broken pipe) both streams are closed: the
    other direction is likely blocked reading a peer that waits on this one,
    and closing its stream ends that read, so the tunnel ends both ways.

    Args:
        reader: Where bytes come from.
        writer: Where they go.
        source: The writer of the stream ``reader`` reads, closed with ``writer`` on a failure.
    """
    try:
        while True:
            chunk = await reader.read(_CHUNK)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()
    except (ConnectionError, OSError):
        writer.close()
        source.close()


async def _pump_response(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    source: asyncio.StreamWriter,
    body: 'asyncio.Future[None]',
) -> None:
    """
    Copy a plain-HTTP response to the engine as :func:`_pump` does, closing both sides once it goes silent.

    While the request's body is still being sent the silence has no bound:
    an upload takes as long as it takes. From the moment it has been sent, a
    destination that sends nothing for :data:`RESPONSE_IDLE_TIMEOUT` seconds
    has both streams closed, so an engine that has gone (whose side is read
    no more after the body) never leaves the handler holding them. The
    engine's side is not what ends the wait: its EOF may be a half-close,
    after which it still reads the response.

    Args:
        reader: The destination's (or the operator's proxy's) connection.
        writer: The engine's.
        source: The writer of the stream ``reader`` reads, closed with ``writer``.
        body: :func:`_forward_body`'s task; its end starts the bound.
    """
    loop = asyncio.get_running_loop()
    heard = loop.time()
    sent: List[float] = []
    body.add_done_callback(lambda _: sent.append(loop.time()))
    try:
        while True:
            # Step 1: wait for the next bytes: a whole bound at a time until
            # the body is sent (a wait that ends then just waits again), then
            # only what is left of it since the later of the body's end and
            # the last bytes heard. A read cut short loses nothing: the bytes
            # stay in the reader's buffer for the next
            wait = RESPONSE_IDLE_TIMEOUT
            if sent:
                wait -= loop.time() - max(heard, sent[0])
            try:
                chunk = await asyncio.wait_for(reader.read(_CHUNK), max(wait, 0.0))
            except asyncio.TimeoutError:
                if sent and loop.time() - max(heard, sent[0]) >= RESPONSE_IDLE_TIMEOUT:
                    # Step 2: silent for the whole bound since the request was
                    # sent: both sides closed, the handler's finally ends it
                    writer.close()
                    source.close()
                    return
                continue
            if not chunk:
                break
            heard = loop.time()
            writer.write(chunk)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()
    except (ConnectionError, OSError):
        writer.close()
        source.close()


def connect_handler(
    *,
    identity: Identity,
    policy: Optional[EgressPolicy] = None,
    checker: Optional[Checker] = None,
    proxy: Optional[UpstreamProxy] = None,
    http_proxy: Optional[UpstreamProxy] = None,
    roots: OperatorRoots = OperatorRoots(),
    extra_refused: Iterable[str] = (),
) -> Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]:
    """
    The CONNECT listener's connection handler, for ``ProxyCore.add_tcp_listener``.

    Behind the operator's own proxy (R368), a destination its checks let
    through goes on through that proxy, as the nodes' libraries sent it
    before: a tunnel with CONNECT to the checked address (HTTPS_PROXY's), a
    plain-HTTP request in absolute form naming it (HTTP_PROXY's); NO_PROXY honoured; a proxy that
    cannot be used (socks5) refused, never gone around. Under
    ``RR_EGRESS_PROXY_RESOLVES`` a name only the proxy resolves goes by name,
    after :func:`~ai.egress.destination.check_proxy_name`.

    Args:
        identity: Recognises the calling engine.
        policy: Who may reach which host (:class:`DefaultPolicy` when None).
        checker: The destination check (:func:`default_checker` when None).
        proxy: The operator's outbound proxy for a tunnel (HTTPS_PROXY, else ALL_PROXY), or None.
        http_proxy: Its proxy for a plain-HTTP request (HTTP_PROXY, else ALL_PROXY), or None.
        roots: The operator's bundles, for an ``https://`` proxy.
        extra_refused: The cluster's own ranges, for a name checked by name.

    Returns:
        The handler.
    """
    policy = policy or DefaultPolicy()
    checker = checker or default_checker()
    refused = tuple(extra_refused)

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        upstream_writer: Optional[asyncio.StreamWriter] = None
        try:
            # Step 1: the request head, bounded in size and time
            try:
                head = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), HEAD_TIMEOUT)
            except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
                return
            if len(head) > MAX_HEAD:
                writer.write(
                    _reply(431, 'Request Header Fields Too Large', 'head_too_large', 'The request head is too large')
                )
                return
            try:
                method, target, headers = _parse_head(head[:-4])
            except ValueError as error:
                # the reason is one of _parse_head's fixed sentences, never the head's text
                writer.write(
                    _reply(400, 'Bad Request', 'bad_request', f'The request is not well-formed HTTP/1.x: {error}')
                )
                return

            # Step 2: a CONNECT tunnel, or one plain-HTTP request in absolute form
            # (what a client sends through HTTP_PROXY for an http:// URL)
            forward: Optional[bytes] = None
            framing: Tuple[str, int] = ('length', 0)
            try:
                if method == 'CONNECT':
                    host, port = _split_target(target)
                else:
                    host, port, forward = _forward_head(method, target, head[:-4])
                    # the one body sent on with it: its framing, judged before anything is sent
                    framing = _body_framing(head[:-4])
            except ValueError as error:
                writer.write(_reply(400, 'Bad Request', 'bad_target', str(error)))
                return

            # Step 3: who asks: a label and an engine's proof, or nobody
            label: Optional[Label] = None
            engine: Optional[EngineRef] = None
            authorization = headers.get('proxy-authorization', '')
            if authorization:
                scheme, _, value = authorization.partition(' ')
                try:
                    if scheme.lower() != 'bearer':
                        raise LabelError('not a bearer label')
                    label = parse_label(value.strip())
                    binding = parse_binding(headers.get(BINDING_HEADER))
                    peer = writer.get_extra_info('peername')
                    engine = await identity.engine_for(headers.get('x-rr-engine'), peer[0] if peer else None)
                    engine = engine.with_binding(binding, CONNECT_CARRIER)
                except (LabelError, IdentityError):
                    writer.write(
                        _reply(
                            407, 'Proxy Authentication Required', 'bad_credential', 'The proxy credential is not valid'
                        )
                    )
                    return

                # A label speaks for one control: only an engine holding it may
                # use it, even here, where no account (and so no grant) is named,
                # and only inside a request of that control (its x-rr-binding, R396:
                # a binding, the explicit none, or absent for an unhooked CONNECT)
                try:
                    await identity.admits(engine, label)
                except IdentityError as error:
                    writer.write(_reply(403, 'Forbidden', error.code, str(error)))
                    return

            # Step 4: the policy, then the destination check
            reason = await policy.refusal(engine, label, host, port)
            if reason is not None:
                writer.write(_reply(403, 'Forbidden', 'egress_refused', reason))
                return
            # The operator's proxy for this request: HTTPS_PROXY's for a tunnel,
            # HTTP_PROXY's for a plain-HTTP request, as the nodes' libraries chose
            chosen = proxy if forward is None else http_proxy
            # (R368, Rod's decision b: where only the operator's proxy resolves
            # public names, a name it alone resolves goes by name, after what
            # this server can still check)
            targets: List[Union[IPAddress, str]] = []
            try:
                if chosen is not None and chosen.by_name and not _is_literal(host) and not bypasses(chosen, host, port):
                    loop = asyncio.get_running_loop()
                    name, checked = await loop.run_in_executor(
                        None, lambda: check_proxy_name(host, port, extra_refused=refused)
                    )
                    if tunnels_by_name(chosen, name, port, checked):
                        # the form checked is the form sent
                        targets = [name]
                    elif checked:
                        # resolved and checked here, and direct (NO_PROXY names
                        # an address of it): those addresses, never a second lookup
                        targets = list(checked)
                if not targets:
                    targets = list(await checker(host, port))
            except DestinationRefused as error:
                # The class, never the address a name resolved to, to the node (R493); the whole refusal (the host
                # and the address) to the operator's log
                _log.warning('The egress proxy refused a CONNECT to %s:%s: %s', _loggable(host), port, _loggable(error))
                writer.write(
                    _reply(
                        403,
                        'Forbidden',
                        'destination_refused',
                        f'The proxy does not reach this destination: {error.kind}',
                        refusal=error.reason,
                    )
                )
                return

            # Step 5: connect to an address the proxy resolved, never to the name:
            # direct, or through the operator's proxy (R368) to that very address
            upstream_reader = None
            failure = 'The destination could not be reached'
            for address in targets:
                try:
                    tunnelled = through_proxy(chosen, host, port, None if isinstance(address, str) else address)
                except UpstreamProxyError as error:
                    # A proxy that cannot be used (socks5) is refused, never gone around
                    writer.write(_reply(502, 'Bad Gateway', 'upstream_unreachable', str(error)))
                    return
                try:
                    if tunnelled and forward is None:
                        upstream_reader, upstream_writer = await tunnel_streams(
                            chosen, str(address), port, CONNECT_TIMEOUT, roots
                        )
                    elif tunnelled:
                        upstream_reader, upstream_writer = await open_proxy(chosen, CONNECT_TIMEOUT, roots)
                        forward = forward_request(chosen, forward, str(address), port)
                    else:
                        upstream_reader, upstream_writer = await asyncio.wait_for(
                            asyncio.open_connection(str(address), port), CONNECT_TIMEOUT
                        )
                    break
                except UpstreamProxyError as error:
                    failure = str(error)
                    # The proxy refusing the tunnel for its own reasons (407,
                    # 403), or failing in any other way (its TLS not verifying,
                    # it not answering), ends the attempt, as in the HTTP and
                    # gRPC relays: no later address is tried, direct or through
                    # it. Only a refusal about this address (ADDRESS_REFUSALS)
                    # tries the next
                    if not (isinstance(error, TunnelRefused) and error.status in ADDRESS_REFUSALS):
                        break
                    continue
                except (OSError, asyncio.TimeoutError):
                    continue
            if upstream_reader is None or upstream_writer is None:
                # host:port to the operator's log, never to the node (R493)
                _log.warning('The egress proxy could not reach %s:%s: %s', _loggable(host), port, _loggable(failure))
                writer.write(_reply(502, 'Bad Gateway', 'upstream_unreachable', failure))
                return

            # Step 6a: a tunnel: both directions until both have ended
            if forward is None:
                writer.write(_reply(200, 'OK'))
                await writer.drain()
                await asyncio.gather(
                    _pump(reader, upstream_writer, writer), _pump(upstream_reader, writer, upstream_writer)
                )
                return

            # Step 6b: one plain-HTTP request: its rewritten head, exactly its
            # framed body, and its response; nothing the engine sends after the
            # body is read (a pipelined request), and the connection ends with
            # the response, so a client cannot reuse it for another host
            upstream_writer.write(forward)
            await upstream_writer.drain()
            body = asyncio.ensure_future(_forward_body(reader, upstream_writer, framing))
            try:
                await _pump_response(upstream_reader, writer, upstream_writer, body)
            finally:
                body.cancel()
        finally:
            for stream in (upstream_writer, writer):
                if stream is not None:
                    try:
                        await stream.drain()
                    except (ConnectionError, OSError):
                        pass
                    stream.close()

    return handle
