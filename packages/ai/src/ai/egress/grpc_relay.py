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
The gRPC relay: gRPC streams carried over HTTP/2 end to end, with the connection's key written into each stream's metadata (egress plan §6.1, E4).

A CONNECT tunnel keeps TLS end to end, so the proxy could never write a key
into it. This relay terminates HTTP/2 on the engine's side instead (cleartext
with prior knowledge on loopback; the k8s hop, which needs TLS, is refused
until it is wired), and opens its own HTTP/2 connection to the provider over
TLS (ALPN ``h2``) with a context of its own. Each stream is relayed:

- **Its type** comes from the gRPC service its ``:path`` names
  (``/milvus.proto.milvus.MilvusService/Search``): the one type that lists
  that service in ``grpcServices`` (``CredentialTypes.for_grpc_service``). A
  stream naming a service no type lists is answered ``UNIMPLEMENTED`` before
  any label is read.
- **Its label** comes from the hooks' ``x-rr-credential`` metadata, with the
  engine's token in ``x-rr-engine``; a client with no hook (pymilvus) writes
  ``<label>:<engine token>`` where its key would go, in the type's own header
  slot (decoded first for a ``base64`` placement). A slot that does not hold
  exactly that is refused, and so is one whose token disagrees with
  ``x-rr-engine``. The slot is never logged.
- **The request** goes upstream with ``:authority`` and ``:scheme`` from the
  connection's origin, every credential-shaped header and the type's slots
  dropped, and the connection's key in those slots; the type's rules judge
  it first (``POST`` and the method's path, the metadata sent, no query).
- **Its body** streams both ways as it comes, frame by frame. Flow control is
  coupled: data from one side is acknowledged only once the other side has
  taken it, so nothing is buffered beyond the windows.
- **Its trailers** (``grpc-status``, ``grpc-message``, ``-bin`` metadata) are
  relayed as trailers; a reset is passed on to the other side.
- **A refusal** of the proxy's own is a trailers-only response (``:status``
  200 and ``grpc-status``), as a gRPC client reads one: 401 is
  ``UNAUTHENTICATED``, 403 ``PERMISSION_DENIED``, an unreachable upstream
  ``UNAVAILABLE``. Its message names the type, never a value.
- **The response** passes the HTTP lane's secret filter: a header or trailer
  holding the connection's key never reaches the engine.

Hardening (the HTTP/2 attacks a server faces):

- the stream cap and the header-list limit hold from the first byte, before
  the engine acknowledges the settings that announce them;
- a burst of resets from the engine (rapid reset, CVE-2023-44487) ends its
  connection with ``ENHANCE_YOUR_CALM``;
- a connection that has not yet proven an engine waits in a bounded pool: at
  its cap the oldest such connection is closed to admit a new one, so idle
  sockets lock no engine out, and one that proves no engine in
  :data:`PRE_PROOF_TIMEOUT` is closed;
- a stream's label must resolve within :data:`GRANT_TIMEOUT`.

Usage: each stream is one request to the meter (bytes each way, the upstream's
``:status`` and the ``grpc-status`` it ended with) and one audit line.
"""

from __future__ import annotations

import asyncio
import base64
import collections
import hashlib
import ipaddress
import logging
import re
import socket
import ssl
import time
from dataclasses import replace
from typing import Any, Callable, Deque, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import quote, unquote, urlsplit

import h2.config
import h2.connection
import h2.errors
import h2.events
import h2.exceptions
import h2.settings
import httpx

from .credential_types import CredentialType, CredentialTypes, pem_problem
from .destination import DestinationRefused, Resolver, check_proxy_name, is_private, resolve_destination
from .flows import FlowError
from .http_relay import (
    CREDENTIAL_HEADER,
    CREDENTIAL_SHAPED,
    ENGINE_HEADER,
    HOP_BY_HOP,
    Meter,
    Refused,
    Rendered,
    Traffic,
    check_request,
    header_values_in,
    render_auth,
    secret_texts,
    unreachable_cause,
)
from .identity import EngineRef, Grant, Identity, IdentityError
from .label import BINDING_HEADER, LabelError, parse_binding, parse_label
from .trust import OperatorRoots, grpc_context
from .upstream_proxy import (
    ADDRESS_REFUSALS,
    TunnelRefused,
    UpstreamProxy,
    UpstreamProxyError,
    bypasses,
    through_proxy,
    tunnel_streams,
    tunnels_by_name,
)

_log = logging.getLogger(__name__)

#: The listener's name (``EgressService`` and the task file's ``ports``).
LISTENER = 'grpc'

#: Connections that have not yet proven an engine, at most; past it the oldest is closed.
MAX_PENDING_CONNECTIONS = 512

#: How many connection CAs (a grpc type's tls.ca) the relay keeps a TLS context for; the oldest goes first.
MAX_CA_CONTEXTS = 64

#: Idle upstream connections (one per origin and CA) one engine connection
#: keeps pooled; past it the least recently used idle one closes, checked when
#: one opens and when one's last stream ends. One carrying a stream is never
#: closed for this (MAX_STREAMS bounds those).
MAX_IDLE_UPSTREAMS = 64

#: Seconds a connection has to prove an engine (a stream whose engine token checks out).
PRE_PROOF_TIMEOUT = 30.0

#: Seconds a stream's label has to resolve (the engine's proof and the grant).
GRANT_TIMEOUT = 10.0

#: Streams open at once on one engine connection.
MAX_STREAMS = 100

#: The largest header list the relay decodes, on either side, in bytes.
MAX_HEADER_LIST = 16 * 1024

#: The receive window the relay grants each stream, on either side.
STREAM_WINDOW = 1 << 20

#: The receive window the relay grants each connection, on either side.
CONNECTION_WINDOW = 1 << 22

#: Resets from the engine within :data:`RESET_WINDOW` seconds that end its connection.
MAX_RESETS = 100

#: The span over which :data:`MAX_RESETS` and :data:`MAX_EMPTY_FRAMES` are counted, in seconds.
RESET_WINDOW = 10.0

#: Empty DATA frames (no END_STREAM) within :data:`RESET_WINDOW` that end a
#: connection, either side: they cost no window, so no window bounds them.
MAX_EMPTY_FRAMES = 100

#: Bytes a connection may send before its first complete request: the preface,
#: settings and one request's headers fit well inside it.
MAX_BEFORE_REQUEST = 64 * 1024

#: Keyring rows whose cut the relay remembers for streams still looking up
#: their grant (:meth:`GrpcRelay.close_row`); the oldest go first.
CUTS_KEPT = 10_000

#: Seconds a connection with no open stream may go without a byte from the engine.
IDLE_TIMEOUT = 300.0

#: Seconds to resolve and connect to a provider.
CONNECT_TIMEOUT = 10.0

#: Seconds one address may take to connect (TCP, a tunnel, TLS) within an attempt's
#: bound: grpcio's own MIN_CONNECT_TIMEOUT, what a node's channel gave each try (A2)
ADDRESS_TIMEOUT = 20.0

#: Seconds a connection that was sent a GOAWAY is drained before it closes.
LINGER = 1.0

#: The most read from a socket at once.
_READ = 64 * 1024

#: gRPC status codes the relay answers with.
OK = 0
UNKNOWN = 2
INVALID_ARGUMENT = 3
DEADLINE_EXCEEDED = 4
PERMISSION_DENIED = 7
UNIMPLEMENTED = 12
INTERNAL = 13
UNAVAILABLE = 14
UNAUTHENTICATED = 16

#: The gRPC status for a refusal's HTTP-style status.
_STATUS_OF = {400: INVALID_ARGUMENT, 401: UNAUTHENTICATED, 403: PERMISSION_DENIED, 503: UNAVAILABLE}

#: Response headers the relay never passes back: framing, and hop-by-hop.
_RESPONSE_DROPPED = frozenset(
    {b'connection', b'keep-alive', b'proxy-connection', b'transfer-encoding', b'upgrade', b'te'}
)

#: The engine's metadata every gRPC call carries on: the protocol's own.
#: Anything else goes on only when its type lists it (``grpcMetadata``).
_PROTOCOL_METADATA = frozenset(
    {b'content-type', b'user-agent', b'grpc-timeout', b'grpc-encoding', b'grpc-accept-encoding'}
)

#: Response headers a body cannot be read without: one holding a secret withholds the response.
_REPRESENTATION = frozenset({b'content-type', b'grpc-encoding'})

#: A response's HTTP status as HTTP/2 carries it: three digits.
_HTTP_STATUS = re.compile(rb'[0-9]{3}')

#: A ``grpc-status`` as the protocol writes it: a decimal code.
_GRPC_STATUS = re.compile(rb'[0-9]{1,3}')

#: The characters ``grpc-message`` carries as they are (gRPC's percent-encoding).
_MESSAGE_SAFE = ''.join(chr(c) for c in range(0x20, 0x7F) if chr(c) != '%')

#: A gRPC service's full name in a request's path: dotted identifiers.
_SERVICE_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*')

#: A gRPC method's name in a request's path.
_METHOD_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')


class _Unopened(ConnectionError):
    """An upstream connection stopped taking streams before a stream sent anything on it."""


class _Refusal(Exception):
    """A stream the relay answers itself: a gRPC status and a message naming no value."""

    def __init__(self, status: int, message: str) -> None:
        """
        Args:
            status: The gRPC status code.
            message: The message, for the engine.
        """
        super().__init__(message)
        self.status = status


def _refusal_of(status: int, message: str) -> _Refusal:
    """A refusal for an HTTP-style status (an ``IdentityError``'s or a ``Refused``'s)."""
    return _Refusal(_STATUS_OF.get(status, PERMISSION_DENIED if 400 <= status < 500 else UNAVAILABLE), message)


def _grpc_message(text: str) -> bytes:
    """A message as ``grpc-message`` carries it: percent-encoded outside printable ASCII, and ``%`` itself."""
    return quote(text, safe=_MESSAGE_SAFE).encode('ascii')


def _trailers_only(status: int, message: str) -> List[Tuple[bytes, bytes]]:
    """A complete gRPC response in one HEADERS frame: what a refusal is."""
    return [
        (b':status', b'200'),
        (b'content-type', b'application/grpc'),
        (b'grpc-status', str(status).encode('ascii')),
        (b'grpc-message', _grpc_message(message)),
    ]


def _trailers_lost(provider: str) -> List[Tuple[bytes, bytes]]:
    """The trailers that end a call whose upstream connection was lost after its answer began: UNAVAILABLE."""
    return [
        (b'grpc-status', str(UNAVAILABLE).encode('ascii')),
        (b'grpc-message', _grpc_message(f'{provider} closed the connection')),
    ]


def is_loopback(peer: Optional[str]) -> bool:
    """
    Whether a connection's peer address is this machine's loopback.

    Args:
        peer: The peer's address (an IPv4-mapped IPv6 address counts as its IPv4 form).

    Returns:
        True for 127.0.0.0/8 and ::1.
    """
    if not peer:
        return False
    try:
        address = ipaddress.ip_address(peer.split('%', 1)[0])
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_loopback


def upstream_context(ca: Optional[str] = None, roots: Optional[OperatorRoots] = None) -> ssl.SSLContext:
    """
    The relay's own TLS context toward providers: certificates verified, ALPN ``h2`` only.

    It is never the engine's shared context (``client.shared_ssl_context``,
    pinned to HTTP/1.1), and nothing but this relay uses it. Built by
    ``trust.grpc_context``: the system's roots, and the operator's bundles beside them.

    Args:
        ca: An extra CA bundle to trust (a test's provider), or None.
        roots: The operator's bundles (``trust.operator_roots``); none when None.

    Returns:
        The context.
    """
    return grpc_context(roots or OperatorRoots(), ca_file=ca)


def _local_settings(conn: h2.connection.H2Connection, *, streams: int) -> None:
    """Announce the relay's limits on a connection, and apply the header limit now (h2 applies it only once acknowledged)."""
    conn.update_settings(
        {
            h2.settings.SettingCodes.MAX_CONCURRENT_STREAMS: streams,
            h2.settings.SettingCodes.MAX_HEADER_LIST_SIZE: MAX_HEADER_LIST,
            h2.settings.SettingCodes.INITIAL_WINDOW_SIZE: STREAM_WINDOW,
            h2.settings.SettingCodes.ENABLE_PUSH: 0,
        }
    )
    conn.decoder.max_header_list_size = MAX_HEADER_LIST
    conn.increment_flow_control_window(CONNECTION_WINDOW - 65535)


class _Wake:
    """A wake-up for waiters on a flow-control window: each wait sees every wake after it began."""

    def __init__(self) -> None:
        self._event = asyncio.Event()

    def wake(self) -> None:
        """Release every current waiter; later waiters wait for the next wake."""
        self._event.set()
        self._event = asyncio.Event()

    async def wait(self) -> None:
        """Wait for the next wake."""
        await self._event.wait()


class _Burst:
    """A count of events within a sliding window: true once there have been too many."""

    def __init__(self, limit: int, window: float) -> None:
        """
        Args:
            limit: The events allowed within the window.
            window: The window, in seconds.
        """
        self._limit = limit
        self._window = window
        self._times: Deque[float] = collections.deque()

    def note(self) -> bool:
        """Count one event now; True when the window now holds more than the limit."""
        now = time.monotonic()
        self._times.append(now)
        while self._times and now - self._times[0] > self._window:
            self._times.popleft()
        return len(self._times) > self._limit


class _DrainingStateMachine(h2.connection.H2ConnectionStateMachine):
    """
    h2's connection state machine, except that a GOAWAY received leaves an open client connection open.

    h2 (4.4.1, measured) closes the connection on a GOAWAY and refuses every
    frame after it, so a call the GOAWAY says will still finish (its id at or
    under the last one named) would be cut off: a provider's graceful restart
    would fail every call in flight. The relay opens no stream after a GOAWAY
    (``_Upstream.usable``) and closes the connection when its last stream ends.
    """

    _transitions = {
        **h2.connection.H2ConnectionStateMachine._transitions,
        (h2.connection.ConnectionState.CLIENT_OPEN, h2.connection.ConnectionInputs.RECV_GOAWAY): (
            None,
            h2.connection.ConnectionState.CLIENT_OPEN,
        ),
    }


class _DrainingConnection(h2.connection.H2Connection):
    """
    An upstream HTTP/2 connection that a provider's GOAWAY drains rather than ends (:class:`_DrainingStateMachine`).

    h2 (4.4.1, measured) also empties what it has queued to send when a
    GOAWAY arrives. Frames queued from the same read before it would be lost:
    a SETTINGS acknowledgement (the provider waits for it, and may end the
    connection without one), a window update, a stream's reset. The streams
    that finish still need them, so the queue is kept.
    """

    def __init__(self, config: h2.config.H2Configuration) -> None:
        """Create the connection with the draining state machine."""
        super().__init__(config)
        self.state_machine = _DrainingStateMachine()

    def clear_outbound_data_buffer(self) -> None:
        """Keep what is queued: h2 calls this only as a GOAWAY arrives, and the relay never does."""


class _PendingPool:
    """
    The connections that have not yet proven an engine, oldest first.

    It never refuses a connection: at its cap the oldest is closed to admit
    the new one, so idle sockets from any local process cannot lock out an
    engine's real connection, and the sockets held stay bounded.
    """

    def __init__(self, cap: int) -> None:
        """
        Args:
            cap: The connections held at most.
        """
        self._cap = cap
        self._held: 'collections.OrderedDict[int, _Downstream]' = collections.OrderedDict()

    def add(self, conn: '_Downstream') -> None:
        """Hold a new connection, closing the oldest when the pool is full."""
        while len(self._held) >= self._cap:
            _, oldest = self._held.popitem(last=False)
            oldest.abort()
        self._held[id(conn)] = conn

    def discard(self, conn: '_Downstream') -> None:
        """Let go of a connection: it proved an engine, or it ended."""
        self._held.pop(id(conn), None)

    def __len__(self) -> int:
        """The connections held."""
        return len(self._held)


class GrpcRelay:
    """
    The gRPC listener's handler: one per proxy, shared by every engine connection.

    ``handle`` is the listener's connection handler (``ProxyCore.add_tcp_listener``).
    """

    def __init__(
        self,
        *,
        identity: Identity,
        types: CredentialTypes,
        flow_client: Optional[httpx.AsyncClient] = None,
        meter: Optional[Meter] = None,
        allow_private: bool = False,
        extra_refused: Iterable[str] = (),
        resolver: Resolver = socket.getaddrinfo,
        context: Optional[ssl.SSLContext] = None,
        loopback_only: bool = True,
        roots: Optional[OperatorRoots] = None,
        proxy: Optional[UpstreamProxy] = None,
    ) -> None:
        """
        Args:
            identity: Recognises the calling engine and resolves its labels.
            types: The credential types; the gRPC ones list their services.
            flow_client: The client a type's token flow mints with (the HTTP
                relay's upstream client); a type with a token flow is refused
                without one.
            meter: Called once per stream sent on, as the HTTP relay calls it.
            allow_private: Let a connection reach loopback and the private
                ranges, in cleartext too (a Milvus on the LAN); never
                link-local or a metadata address.
            extra_refused: The cluster's pod and service ranges, refused as well.
            resolver: ``socket.getaddrinfo`` or a stand-in.
            context: The TLS context toward providers (:func:`upstream_context`).
            loopback_only: Refuse a peer that is not this machine's loopback,
                at accept: the hop is cleartext and a slot carries the
                engine's token, so it never crosses a network.
            roots: The operator's CA bundles (``trust.operator_roots``), which
                a connection's own CA context trusts beside its CA; none when None.
            proxy: The operator's outbound proxy (``upstream_proxy.proxy_settings``):
                a checked address is reached through it with CONNECT (R368); None goes direct.
        """
        self.identity = identity
        self.types = types
        self.flow_client = flow_client
        self.meter = meter
        self.allow_private = allow_private
        self.extra_refused = tuple(extra_refused)
        self.resolver = resolver
        self.roots = roots or OperatorRoots()
        self.proxy = proxy
        self.context = context or upstream_context(roots=self.roots)
        # A connection's own CA (its type's tls.ca), a context each, by its PEM's digest
        self.ca_contexts: 'collections.OrderedDict[str, ssl.SSLContext]' = collections.OrderedDict()
        self.loopback_only = loopback_only
        self.pending = _PendingPool(MAX_PENDING_CONNECTIONS)
        self.connections: Set[_Downstream] = set()
        # Each keyring row cut, at the epoch it was cut at: a stream whose
        # grant lookup began before the cut is refused once it has the grant
        self.epoch = 0
        self.cut_rows: Dict[str, int] = {}

    def context_for(self, provider: CredentialType, grant: Grant) -> Tuple[str, ssl.SSLContext]:
        """
        The TLS context a connection's calls go upstream with, and the key its connections are pooled by.

        A connection whose type reads ``tls.ca`` and fills it gets a context of
        its own (``trust.grpc_context``: the system's roots, the operator's,
        and its CA), kept for :data:`MAX_CA_CONTEXTS` CAs at most. A context
        needs no closing (each upstream connection holds its own), so one put
        out cuts nothing. Any other connection uses the relay's context.

        Args:
            provider: The connection's type.
            grant: Its grant: its plain fields hold the CA.

        Returns:
            ``('', the relay's context)``, or ``(the CA's SHA-256, its context)``.

        Raises:
            _Refusal: PERMISSION_DENIED for a CA that is not PEM (refused at
                save; kept for a row saved before), before anything is sent.
        """
        tls = provider.tls
        ca = grant.fields.get(tls.ca) if tls is not None and tls.ca else None
        if not isinstance(ca, str) or not ca.strip():
            return '', self.context
        key = hashlib.sha256(ca.encode('utf-8')).hexdigest()
        context = self.ca_contexts.get(key)
        if context is not None:
            self.ca_contexts.move_to_end(key)
            return key, context
        problem = pem_problem(tls.ca, ca)
        if problem:
            raise _Refusal(PERMISSION_DENIED, f'The {provider.name} connection cannot be used: {problem}')
        context = self.ca_contexts[key] = grpc_context(self.roots, ca_pem=ca)
        if len(self.ca_contexts) > MAX_CA_CONTEXTS:
            self.ca_contexts.popitem(last=False)
        return key, context

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """
        Serve one engine connection until it ends.

        Args:
            reader: The connection's reader.
            writer: The connection's writer.
        """
        # Step 1: loopback only, refused before anything is read or held
        peername = writer.get_extra_info('peername')
        peer = peername[0] if isinstance(peername, tuple) and peername else None
        if self.loopback_only and not is_loopback(peer):
            writer.transport.abort()
            return

        # Step 2: the connection, held in the pending pool until it proves an engine
        conn = _Downstream(self, reader, writer, peer)
        self.connections.add(conn)
        try:
            await conn.run()
        finally:
            self.connections.discard(conn)

    def close_engine(self, engine_id: str) -> None:
        """
        End every connection an engine opened, once its token is revoked: its streams stop now.

        Args:
            engine_id: The engine launch.
        """
        for conn in list(self.connections):
            if conn.engine_id == engine_id:
                conn.abort()

    def close_control(self, control_id: str) -> None:
        """
        Reset every stream on a control's grant, once the control lets go of its engine.

        Args:
            control_id: The control (``=control/<hex>``).
        """
        for conn in list(self.connections):
            conn.reset_control(control_id)

    def close_row(self, row_id: str) -> None:
        """
        Reset every stream whose grant came from one keyring row: the row was deleted, or its secret, fields, scopes or status changed.

        A stream still looking up its grant is refused once it has it, if
        that lookup began before this cut (the grant it gets may be the
        row's old one). Every change cuts, one that only widens what the row
        allows as well: the engine calls again under the row as it is now.

        Args:
            row_id: The row's id; an empty one cuts nothing.
        """
        if not row_id:
            return
        self.epoch += 1
        self.cut_rows.pop(row_id, None)
        self.cut_rows[row_id] = self.epoch
        while len(self.cut_rows) > CUTS_KEPT:
            del self.cut_rows[next(iter(self.cut_rows))]
        for conn in list(self.connections):
            conn.reset_row(row_id)


class _Downstream:
    """One engine connection: the HTTP/2 server side, its streams and its upstream connections."""

    def __init__(
        self, relay: GrpcRelay, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, peer: Optional[str]
    ) -> None:
        self.relay = relay
        self.reader = reader
        self.writer = writer
        self.peer = peer
        self.engine_id = ''
        self.h2 = h2.connection.H2Connection(
            h2.config.H2Configuration(client_side=False, header_encoding=None, validate_inbound_headers=True)
        )
        self.streams: Dict[int, _Stream] = {}
        # By (origin, the CA's key): two connections to one host with unlike CAs
        # never share a TLS session. Least recently used first: an origin's CA
        # that changes leaves its old entry idle, closed past MAX_IDLE_UPSTREAMS
        self.upstreams: 'collections.OrderedDict[Tuple[str, str], _Upstream]' = collections.OrderedDict()
        # Upstream connections replaced after a GOAWAY or a loss: closed once
        # their last stream ends, and with this connection at the latest
        self.retired: List[_Upstream] = []
        self.window = _Wake()
        self.closed = False
        self._resets = _Burst(MAX_RESETS, RESET_WINDOW)
        self._empty = _Burst(MAX_EMPTY_FRAMES, RESET_WINDOW)
        self._proven = False
        self._calm = False
        self._goaway_sent = False
        self._aborted = False
        # Bytes read before the first complete request: h2 buffers an unfinished
        # header block (up to 64 CONTINUATION frames) before it checks its size
        self._before_request = 0
        self._requested = False

    # ---- lifetime ---------------------------------------------------------------

    async def run(self) -> None:
        """Read frames until the engine hangs up, misbehaves, idles out or never proves an engine."""
        loop = asyncio.get_running_loop()
        self.h2.initiate_connection()
        _local_settings(self.h2, streams=MAX_STREAMS)
        self.flush()
        self.relay.pending.add(self)
        proof_timer = loop.call_later(PRE_PROOF_TIMEOUT, self._proof_expired)
        try:
            while not self.closed:
                try:
                    data = await asyncio.wait_for(self.reader.read(_READ), IDLE_TIMEOUT)
                except asyncio.TimeoutError:
                    if self.streams:
                        continue
                    self.goaway(h2.errors.ErrorCodes.NO_ERROR)
                    break
                except (ConnectionError, OSError):
                    break
                if not data:
                    break
                if not self._requested:
                    self._before_request += len(data)
                try:
                    events = self.h2.receive_data(data)
                except h2.exceptions.ProtocolError as error:
                    # a flood, a header list past the limit, a stream past the
                    # cap, a broken frame: the connection ends, saying why
                    code = getattr(error, 'error_code', None) or h2.errors.ErrorCodes.PROTOCOL_ERROR
                    self.goaway(code)
                    break
                for event in events:
                    self._event(event)
                # A connection that has sent no complete request yet holds no
                # more than a request's headers: an unfinished header block
                # held open (CONTINUATION frames) is ended, not buffered. Judged
                # once the read is parsed, so the read that completes the first
                # request is never charged for the DATA after it; h2 buffers at
                # most one read past the cap
                if self._calm or (not self._requested and self._before_request > MAX_BEFORE_REQUEST):
                    self.goaway(h2.errors.ErrorCodes.ENHANCE_YOUR_CALM)
                    break
                self.flush()
                await self.drain()
        finally:
            proof_timer.cancel()
            self.relay.pending.discard(self)
            await self._close()

    def _proof_expired(self) -> None:
        """No stream proved an engine in time: the connection ends, as gracefully as HTTP/2 allows."""
        if not self._proven and not self.closed:
            self.goaway(h2.errors.ErrorCodes.NO_ERROR)
            self.abort()

    def proven(self, engine: EngineRef) -> None:
        """
        A stream's engine token checked out: the connection leaves the pending pool, its engine known.

        A connection serves one engine: a stream proving another is refused by the caller.
        """
        if not self._proven:
            self._proven = True
            self.engine_id = engine.engine_id
            self.relay.pending.discard(self)

    def abort(self) -> None:
        """End the connection now: every stream's task is cancelled as the read loop ends."""
        if self.closed:
            return
        self.closed = True
        self._aborted = True
        self.window.wake()
        try:
            self.writer.transport.abort()
        except Exception:  # noqa: BLE001 - the transport is already gone
            pass

    async def _close(self) -> None:
        """Stop every stream and upstream connection, then the socket."""
        self.closed = True
        self.window.wake()
        streams = list(self.streams.values())
        for stream in streams:
            stream.cancel()
        for stream in streams:
            if stream.task is not None:
                try:
                    await stream.task
                except BaseException:  # noqa: BLE001 - a cancelled stream's own end
                    pass
        for upstream in [*self.upstreams.values(), *self.retired]:
            await upstream.close()
        self.upstreams.clear()
        self.retired.clear()
        if self._goaway_sent and not self._aborted:
            await self._linger()
        try:
            self.writer.close()
        except Exception:  # noqa: BLE001 - the transport is already gone
            pass

    async def _linger(self) -> None:
        """
        After a GOAWAY: half-close, and discard what the engine still sends for at most :data:`LINGER` seconds.

        Closing a socket whose received bytes are unread resets it, and a
        reset can discard the GOAWAY before the engine reads it; draining
        first lets the engine see why the connection ended.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + LINGER
        try:
            # An engine that stopped reading would hold the drain for good: the
            # deadline bounds it too, and past it the socket is dropped
            try:
                await asyncio.wait_for(self.writer.drain(), LINGER)
            except asyncio.TimeoutError:
                self.writer.transport.abort()
                return
            if self.writer.can_write_eof():
                self.writer.write_eof()
            while (remaining := deadline - loop.time()) > 0:
                if not await asyncio.wait_for(self.reader.read(_READ), remaining):
                    break
        except (asyncio.TimeoutError, ConnectionError, OSError, RuntimeError):
            pass

    def reset_control(self, control_id: str) -> None:
        """Reset the streams on a control's grant."""
        for stream in list(self.streams.values()):
            if stream.control_id == control_id:
                stream.cut()

    def reset_row(self, row_id: str) -> None:
        """Reset the streams whose grant came from a keyring row."""
        for stream in list(self.streams.values()):
            if stream.row_id == row_id:
                stream.cut()

    # ---- frames in ----------------------------------------------------------------

    def _event(self, event: h2.events.Event) -> None:
        """Act on one event from the engine."""
        if isinstance(event, h2.events.RequestReceived):
            self._requested = True
            # The relay's own cap, from the first byte: h2 applies the
            # announced one only once the engine acknowledges it
            if len(self.streams) >= MAX_STREAMS:
                self.h2.reset_stream(event.stream_id, h2.errors.ErrorCodes.REFUSED_STREAM)
                return
            stream = _Stream(self, event.stream_id, event.headers)
            self.streams[event.stream_id] = stream
            stream.task = asyncio.get_running_loop().create_task(stream.run())
        elif isinstance(event, h2.events.DataReceived):
            # An empty frame costs no window, so windows do not bound it: it is
            # never queued, and a burst of them ends the connection (CVE-2019-9518)
            if not event.data and event.stream_ended is None:
                # padding still counts against the window: its credit goes back
                self.ack(event.stream_id, event.flow_controlled_length)
                if self._empty.note():
                    self._calm = True
                return
            stream = self.streams.get(event.stream_id)
            if stream is not None:
                stream.from_engine(event.data, event.flow_controlled_length)
            else:
                # a stream already answered: its window is given back at once
                self.ack(event.stream_id, event.flow_controlled_length)
        elif isinstance(event, (h2.events.StreamEnded, h2.events.TrailersReceived)):
            stream = self.streams.get(event.stream_id)
            if stream is not None:
                stream.engine_ended()
        elif isinstance(event, h2.events.StreamReset):
            self._note_reset()
            stream = self.streams.pop(event.stream_id, None)
            if stream is not None:
                stream.reset_by_engine()
        elif isinstance(event, (h2.events.WindowUpdated, h2.events.RemoteSettingsChanged)):
            self.window.wake()
        elif isinstance(event, h2.events.ConnectionTerminated):
            self.closed = True
            self.window.wake()

    def _note_reset(self) -> None:
        """Count a reset from the engine; too many in the window ends the connection (rapid reset)."""
        if self._resets.note():
            self._calm = True

    # ---- frames out ---------------------------------------------------------------

    def flush(self) -> None:
        """Write what h2 has queued."""
        data = self.h2.data_to_send()
        if data and not self.closed:
            try:
                self.writer.write(data)
            except Exception:  # noqa: BLE001 - the transport is gone; the read loop ends
                self.abort()

    async def drain(self) -> None:
        """Wait while the engine reads slower than the relay writes."""
        if self.closed:
            return
        try:
            await self.writer.drain()
        except (ConnectionError, OSError):
            self.abort()

    def goaway(self, code: int) -> None:
        """Tell the engine the connection ends, and why."""
        try:
            self.h2.close_connection(error_code=code)
        except h2.exceptions.ProtocolError:
            pass
        self._goaway_sent = True
        self.flush()

    def send_headers(self, stream_id: int, headers: List[Tuple[bytes, bytes]], end: bool) -> None:
        """Send a stream's headers or trailers, unless the stream is gone."""
        try:
            self.h2.send_headers(stream_id, headers, end_stream=end)
        except (h2.exceptions.StreamClosedError, h2.exceptions.ProtocolError):
            return
        self.flush()

    async def send_data(self, stream_id: int, data: bytes) -> None:
        """
        Send a stream's data as the engine's windows allow.

        Raises:
            ConnectionError: The connection or the stream ended first.
        """
        view = memoryview(data)
        while view:
            if self.closed:
                raise ConnectionError('the engine connection ended')
            try:
                room = min(self.h2.local_flow_control_window(stream_id), self.h2.max_outbound_frame_size)
            except (h2.exceptions.StreamClosedError, h2.exceptions.NoSuchStreamError):
                raise ConnectionError('the engine stream ended') from None
            if room <= 0:
                await self.window.wait()
                continue
            chunk, view = view[:room], view[room:]
            try:
                self.h2.send_data(stream_id, bytes(chunk))
            except (h2.exceptions.StreamClosedError, h2.exceptions.ProtocolError):
                raise ConnectionError('the engine stream ended') from None
            self.flush()
            await self.drain()

    def end_stream(self, stream_id: int) -> None:
        """End a stream from the relay's side with an empty DATA frame."""
        try:
            self.h2.end_stream(stream_id)
        except (h2.exceptions.StreamClosedError, h2.exceptions.ProtocolError):
            return
        self.flush()

    def reset(self, stream_id: int, code: int) -> None:
        """Reset a stream toward the engine."""
        try:
            self.h2.reset_stream(stream_id, error_code=code)
        except (h2.exceptions.StreamClosedError, h2.exceptions.ProtocolError):
            return
        self.flush()

    def ack(self, stream_id: int, size: int) -> None:
        """Give the engine back window for data the other side has taken (h2 gives back the connection's share for a closed stream too)."""
        if size <= 0 or self.closed:
            return
        try:
            self.h2.acknowledge_received_data(size, stream_id)
        except h2.exceptions.ProtocolError:
            return
        self.flush()

    # ---- upstream connections -------------------------------------------------------

    async def upstream_for(
        self,
        origin: str,
        tls_key: str = '',
        context: Optional[ssl.SSLContext] = None,
        timeout: Optional[float] = CONNECT_TIMEOUT,
    ) -> '_Upstream':
        """
        This connection's HTTP/2 connection to an origin, with a TLS context, opened on first use.

        Args:
            origin: The provider's origin.
            tls_key: The key its context is pooled by (``GrpcRelay.context_for``): ``''`` for the relay's own.
            context: That context; the relay's own when None.
            timeout: The bound on opening it (the type's connect timeout): an
                attempt past it fails, and leaves the pool, for every stream
                waiting on it, so the next stream makes a fresh one.

        Raises:
            DestinationRefused: The origin's address is refused.
            OSError: It could not be reached, or speaks no HTTP/2.
        """
        pool_key = (origin, tls_key)
        upstream = self.upstreams.get(pool_key)
        if upstream is None or not upstream.usable:
            # One replaced after a GOAWAY or a loss still carries its own
            # streams: it is closed when the last of them ends (Stream.run's
            # forget), and with this connection at the latest
            if upstream is not None:
                # the list keeps only those still carrying streams: one closed
                # since goes, so a long-lived connection does not grow it
                self.retired = [old for old in self.retired if not old.closed]
                self.retired.append(upstream)
                upstream.retire()
            upstream = _Upstream(self.relay, origin, context, on_idle=self._trim_upstreams)
            self.upstreams[pool_key] = upstream
            self.upstreams.move_to_end(pool_key)
            # The attempt is the connection's, not this stream's: it runs as a
            # task of its own, so a stream cancelled while it waits (its
            # engine gone, its control cut) leaves it to the others waiting on it
            attempt = asyncio.get_running_loop().create_task(upstream.connect(timeout))

            def settled(done: 'asyncio.Task', upstream: '_Upstream' = upstream) -> None:
                # A failed attempt leaves the map, whoever is still waiting (a
                # replacement entry under the same key is left alone)
                if done.cancelled() or done.exception() is not None:
                    if self.upstreams.get(pool_key) is upstream:
                        del self.upstreams[pool_key]
                    return
                # Up: the most recently used now, so the trim never takes it
                # before its streams open, and an older idle one past the bound
                # closes; the pool does this, so a stream cancelled while it
                # waited (never reaching this) leaves no extra idle connection
                if self.upstreams.get(pool_key) is upstream:
                    self.upstreams.move_to_end(pool_key)
                self._trim_upstreams()

            attempt.add_done_callback(settled)
            await asyncio.shield(attempt)
        else:
            self.upstreams.move_to_end(pool_key)
            await upstream.ready()
        return upstream

    def _trim_upstreams(self) -> None:
        """Close the least recently used idle upstream connections past :data:`MAX_IDLE_UPSTREAMS` (when one opens, and when one's last stream ends)."""
        idle = [key for key, upstream in self.upstreams.items() if upstream.idle]
        for key in idle[: max(0, len(idle) - MAX_IDLE_UPSTREAMS)]:
            self.upstreams.pop(key).retire()


class _Stream:
    """One engine stream, relayed to one upstream stream."""

    def __init__(self, down: _Downstream, stream_id: int, headers: List[Tuple[bytes, bytes]]) -> None:
        self.down = down
        self.stream_id = stream_id
        self.headers = headers
        self.task: Optional[asyncio.Task] = None
        self.inbox: 'asyncio.Queue[Optional[Tuple[bytes, int]]]' = asyncio.Queue()
        self.control_id = ''
        self.row_id = ''
        self.up: Optional[_Upstream] = None
        self.up_id = 0
        self.answered = False
        self.traffic: Optional[Traffic] = None
        self.grant: Optional[Grant] = None
        self._clock = 0.0

    # ---- from the connection ----------------------------------------------------------

    def from_engine(self, data: bytes, size: int) -> None:
        """Queue the engine's data; its window is given back once upstream takes it."""
        self.inbox.put_nowait((data, size))

    def engine_ended(self) -> None:
        """The engine's half of the stream is done."""
        self.inbox.put_nowait(None)

    def reset_by_engine(self) -> None:
        """The engine reset the stream: stop, and reset the upstream stream."""
        self.cancel()
        # A task cancelled before its first step never runs its own cleanup
        # (a request, its DATA and its reset in one read): the DATA it was
        # queued gives its window back here; run's cleanup finds the inbox empty
        while not self.inbox.empty():
            item = self.inbox.get_nowait()
            if item is not None:
                self.down.ack(self.stream_id, item[1])

    def cancel(self) -> None:
        """Stop the stream's task; the upstream stream is reset as it ends."""
        if self.task is not None and not self.task.done():
            self.task.cancel()

    def cut(self) -> None:
        """Reset the stream on both sides: its grant is no longer held."""
        self.down.reset(self.stream_id, h2.errors.ErrorCodes.CANCEL)
        self.cancel()

    # ---- the relay ---------------------------------------------------------------

    async def run(self) -> None:
        """Relay the stream; whatever ends it, the upstream stream is reset if open and the meter told once."""
        try:
            await self._run()
        except _Refusal as refusal:
            self._answer(refusal.status, str(refusal))
        except asyncio.CancelledError:
            pass
        except Exception as error:  # noqa: BLE001 - logged by its type only
            # never its text or traceback: an h2 error can quote a header's
            # value, and a slot carries the engine's token
            _log.error('A gRPC stream failed in the relay: %s', type(error).__name__)
            if not self.answered:
                self._answer(INTERNAL, 'The proxy failed while relaying this call')
            else:
                self.down.reset(self.stream_id, h2.errors.ErrorCodes.INTERNAL_ERROR)
        finally:
            if self.up is not None and self.up_id:
                self.up.reset(self.up_id, h2.errors.ErrorCodes.CANCEL)
                self.up.forget(self.up_id)
            self.down.streams.pop(self.stream_id, None)
            # data the engine sent that no one took: its window goes back
            while not self.inbox.empty():
                item = self.inbox.get_nowait()
                if item is not None:
                    self.down.ack(self.stream_id, item[1])
            self._tell()

    def _answer(self, status: int, message: str) -> None:
        """End the stream with the relay's own trailers-only response, unless headers went already."""
        if self.answered:
            self.down.reset(self.stream_id, h2.errors.ErrorCodes.CANCEL)
            return
        self.answered = True
        if self.traffic is not None:
            self.traffic.grpc_status = status
        self.down.send_headers(self.stream_id, _trailers_only(status, message), end=True)

    def _tell(self) -> None:
        """Once per stream sent on: the meter gets the grant and what moved."""
        traffic, grant, meter = self.traffic, self.grant, self.down.relay.meter
        if traffic is None or grant is None:
            return
        traffic.duration = time.perf_counter() - self._clock
        self.traffic = None
        if meter is not None:
            try:
                meter(grant, traffic)
            except Exception:  # noqa: BLE001 - a meter that fails never reaches the engine
                _log.exception('The egress meter failed for %s', traffic.provider)

    async def _run(self) -> None:
        """The stream, step by step."""
        relay = self.down.relay
        started, self._clock = time.time(), time.perf_counter()
        headers = self.headers

        # Step 1: a gRPC request: POST to /<service>/<method>, gRPC content
        def first(name: bytes) -> Optional[str]:
            for key, value in headers:
                if key == name:
                    return value.decode('latin-1')
            return None

        method, path, ctype_header = first(b':method'), first(b':path') or '', first(b'content-type') or ''
        if not ctype_header.startswith('application/grpc'):
            self.answered = True
            self.down.send_headers(self.stream_id, [(b':status', b'415')], end=True)
            return
        # /<service>/<method>, each a plain identifier (a service dotted): no
        # escape, query or other text a server might read another way
        parts = path.split('/')
        if (
            method != 'POST'
            or len(parts) != 3
            or parts[0]
            or not _SERVICE_NAME.fullmatch(parts[1])
            or not _METHOD_NAME.fullmatch(parts[2])
        ):
            raise _Refusal(UNIMPLEMENTED, 'The proxy relays gRPC calls to /<service>/<method> only')

        # Step 2: the type that serves the service, before any label is read
        provider = relay.types.for_grpc_service(parts[1])
        if provider is None:
            raise _Refusal(UNIMPLEMENTED, 'No credential type the proxy serves takes this gRPC service')

        # Step 3: the label and the engine's token: the hooks' metadata, else
        # "<label>:<token>" in the type's own slot
        label_text, token = self._label_and_token(provider, first)

        # Step 4: the calling engine, then what its label may reach inside the
        # call's binding (its x-rr-binding metadata, R396), in a bounded time.
        # A keyring row cut during the lookup refuses the stream: the grant
        # may be the row's old one; from here a cut resets it (close_row)
        since = relay.epoch
        try:
            engine, grant = await asyncio.wait_for(
                self._grant(provider, label_text, token, first(BINDING_HEADER.encode())), GRANT_TIMEOUT
            )
        except asyncio.TimeoutError:
            raise _Refusal(UNAVAILABLE, f'The {provider.name} credential could not be checked in time') from None
        self.control_id = grant.control_id
        self.row_id = grant.row_id
        if grant.row_id and relay.cut_rows.get(grant.row_id, -1) > since:
            raise _Refusal(UNAVAILABLE, f'The {provider.name} connection changed while the call was checked')

        # Step 5: a token trade, after the rules pass with a stand-in, so a refused call mints nothing
        if provider.token_flow is not None:
            stand_in = replace(grant, secrets={**grant.secrets, **{n: 'minted' for n in provider.token_flow.provides}})
            self._prepare(provider, stand_in, path)
            if relay.flow_client is None:
                raise _Refusal(PERMISSION_DENIED, f'The {provider.name} credential cannot be used here')
            try:
                minted = await provider.token_flow.fields(grant, relay.flow_client)
            except FlowError as error:
                raise _refusal_of(error.status, str(error)) from None
            grant = replace(grant, secrets={**grant.secrets, **minted})

        # Step 6: the request as it goes upstream, refused when the rules do not let it through;
        # the TLS context its connection's CA asks for (a CA that is not PEM refused here, before sending)
        upstream_headers, origin = self._prepare(provider, grant, path)
        tls_key, context = relay.context_for(provider, grant)

        # Step 7: the upstream connection and stream; from here the stream is sent on and metered
        self.grant = grant
        self.traffic = Traffic(
            provider.name,
            0,
            engine_id=engine.engine_id,
            control_id=grant.control_id,
            node_id=grant.account,
            method='POST',
            origin=origin,
            path=path,
            started=started,
        )
        try:
            # A connection that stops taking streams (a provider's GOAWAY) before
            # this call sent anything leaves it to a replacement, once
            for attempt in range(2):
                # the type's own connect timeout, where its cluster is slow to accept
                connect_wait = provider.timeouts.connect or CONNECT_TIMEOUT
                self.up = await asyncio.wait_for(
                    self.down.upstream_for(origin, tls_key, context, connect_wait), connect_wait
                )
                try:
                    self.up_id = await self.up.open_stream(upstream_headers)
                    break
                except _Unopened:
                    if attempt:
                        raise
        except DestinationRefused as refused:
            self.traffic.status = 403
            # The node is told the class and the connection's name, never a host or an address (R493); the
            # operator's log keeps the whole refusal (the host, the address it resolved to), as the ruling says
            _log.warning('The egress proxy refused the %s connection: %s', provider.name, refused)
            raise _Refusal(
                PERMISSION_DENIED, f'{provider.name}: the proxy does not reach its destination: {refused.kind}'
            ) from None
        except asyncio.TimeoutError:
            self.traffic.status = 504
            raise _Refusal(UNAVAILABLE, f'{provider.name} could not be reached in time') from None
        except (OSError, ConnectionError, h2.exceptions.ProtocolError) as error:
            # Its cause named, as the HTTP relay names it (O16): a certificate the relay does not trust says so
            self.traffic.status = 502
            raise _Refusal(UNAVAILABLE, f'{provider.name} could not be reached: {unreachable_cause(error)}') from None

        # Step 8: both directions at once, until the response ends
        leaks = secret_texts(grant, provider)
        to_upstream = asyncio.get_running_loop().create_task(self._engine_to_upstream())
        try:
            await self._upstream_to_engine(provider, leaks)
        finally:
            to_upstream.cancel()
            try:
                await to_upstream
            except BaseException:  # noqa: BLE001 - its own end
                pass

    def _label_and_token(self, provider: CredentialType, first: Any) -> Tuple[str, Optional[str]]:
        """
        The label a stream carries and the engine token beside it.

        Raises:
            _Refusal: No label; a slot that is not exactly ``<label>:<token>``;
                a slot token that disagrees with ``x-rr-engine``.
        """
        hooked, header_token = first(CREDENTIAL_HEADER.encode()), first(ENGINE_HEADER.encode())
        if hooked:
            return hooked, header_token
        for placement in provider.placements('header'):
            text = placement.slot_text(first(placement.name.encode()))
            if not text:
                continue
            label_text, sep, slot_token = text.partition(':')
            if not sep or not label_text or not slot_token or ':' in slot_token:
                raise _Refusal(UNAUTHENTICATED, f'The {provider.name} credential slot holds no label and engine token')
            if header_token and header_token != slot_token:
                raise _Refusal(UNAUTHENTICATED, 'The request carries two engine tokens that disagree')
            return label_text, slot_token
        raise _Refusal(UNAUTHENTICATED, 'The request carries no credential label')

    async def _grant(
        self, provider: CredentialType, label_text: str, token: Optional[str], binding_text: Optional[str] = None
    ) -> Tuple[EngineRef, Grant]:
        """
        The engine's proof and the label's grant, inside the call's binding (R396).

        Args:
            provider: The credential type serving the call's service.
            label_text: The label the call carries.
            token: The engine's token beside it.
            binding_text: The call's ``x-rr-binding`` metadata: a binding, the
                explicit none (``-``, a hook outside a request), or None for a
                call made without the hooks (static metadata), which is
                unhooked (R396).

        Raises:
            _Refusal: The label or the binding is malformed, the engine or the
                grant is refused (a binding that is not the label's control's
                among it), the grant is another type's, or the connection
                serves another engine.
        """
        try:
            label = parse_label(label_text)
            binding = parse_binding(binding_text)
        except LabelError:
            raise _Refusal(UNAUTHENTICATED, 'The request carries a malformed credential label or binding') from None
        # The stream answers for its label's control from here, before any
        # lookup: a control released (or its accounts changed) while the
        # engine or the grant is looked up resets it (cut cancels the await)
        self.control_id = label.control_id
        relay = self.down.relay
        try:
            engine = await relay.identity.engine_for(token, self.down.peer)
            # one engine per connection: the first proof decides it
            if self.down.engine_id and engine.engine_id != self.down.engine_id:
                raise _Refusal(UNAUTHENTICATED, 'This connection serves another engine')
            self.down.proven(engine)
            grant = await relay.identity.grant(engine.with_binding(binding, provider.name), label, provider.name)
        except IdentityError as error:
            raise _refusal_of(error.status, str(error)) from None
        if grant.provider != provider.name:
            raise _Refusal(PERMISSION_DENIED, f'Account {label.account!r} is not a {provider.name} account')
        return engine, grant

    def _prepare(self, provider: CredentialType, grant: Grant, path: str) -> Tuple[List[Tuple[bytes, bytes]], str]:
        """
        The upstream request's headers on a grant, refused when the type's rules do not let it through.

        Returns:
            (the header list, the origin it goes to).

        Raises:
            _Refusal: The connection's origin is not one the relay sends to,
                its placements cannot be written, or the rules refuse.
        """
        # Step 1: where it goes: https, or cleartext h2 where private addresses are allowed
        # (a gRPC request has no room for a base path, so an origin with one,
        # or with user info, or one that is not ASCII is not used)
        try:
            parts = urlsplit(grant.origin)
            authority_bytes = parts.netloc.encode('ascii')
        except (ValueError, UnicodeEncodeError):
            raise _Refusal(
                PERMISSION_DENIED, f'The {provider.name} connection has no origin the proxy sends gRPC to'
            ) from None
        if (
            parts.scheme not in ('https', 'http')
            or not parts.hostname
            or '@' in parts.netloc
            or parts.path not in ('', '/')
            or parts.query
            or parts.fragment
        ):
            raise _Refusal(PERMISSION_DENIED, f'The {provider.name} connection has no origin the proxy sends gRPC to')
        if parts.scheme == 'http' and not self.down.relay.allow_private:
            raise _Refusal(PERMISSION_DENIED, f'The proxy sends a {provider.name} key over TLS only')
        authority = parts.netloc
        origin = f'{parts.scheme}://{authority}'

        # Step 2: the placements, written
        try:
            rendered: Rendered = render_auth(provider, grant)
        except Refused as refused:
            raise _refusal_of(refused.status, str(refused)) from None

        # Step 3: of the engine's metadata, only gRPC's own and what the type
        # lists (grpcMetadata) goes on: any other name is dropped, so an engine
        # cannot send a provider a header that changes what the key may do
        # (Milvus's sourceid, CVE-2025-64513) or where it lands. Never the
        # type's slots or a credential, whatever the type lists; then the key
        forwarded = _PROTOCOL_METADATA | {name.encode('latin-1') for name in provider.grpc_metadata}
        drop = {name.encode('latin-1') for name in (HOP_BY_HOP | CREDENTIAL_SHAPED)}
        drop |= {p.name.encode('latin-1') for p in provider.placements('header')}
        kept = [(k, v) for k, v in self.headers if k in forwarded and k not in drop]
        sent = [
            (b':method', b'POST'),
            (b':scheme', parts.scheme.encode('ascii')),
            (b':authority', authority_bytes),
            (b':path', path.encode('latin-1')),
            *kept,
            (b'te', b'trailers'),
            *((name.encode('latin-1'), value.encode('latin-1')) for name, value in rendered.headers),
        ]

        # Step 4: the rules, on the method's path and the metadata as sent
        judged = [('host', authority)] + [
            (k.decode('latin-1'), v.decode('latin-1')) for k, v in sent if not k.startswith(b':')
        ]
        try:
            check_request(provider, grant.targets, 'POST', path, header_values_in(judged), '')
        except Refused as refused:
            raise _refusal_of(refused.status, str(refused)) from None
        return sent, origin

    async def _engine_to_upstream(self) -> None:
        """The engine's data upstream as the provider's windows allow; each piece's window goes back once sent."""
        assert self.up is not None
        while True:
            item = await self.inbox.get()
            if item is None:
                self.up.end_stream(self.up_id)
                return
            data, size = item
            try:
                await self.up.send_data(self.up_id, data)
                if self.traffic is not None:
                    self.traffic.bytes_out += len(data)
            finally:
                # sent or not (a cancel while it waits for a window), the piece
                # taken from the inbox gives its window back
                self.down.ack(self.stream_id, size)

    def _forget_refused_token(self, provider: CredentialType, grpc_status: Optional[int]) -> None:
        """
        Tell the type's token flow the provider refused the token this stream carried, as the HTTP relay does on a 401.

        Only UNAUTHENTICATED (16) says the token itself was refused; a
        PERMISSION_DENIED or UNAVAILABLE says nothing about it. The grant
        holds the token the stream used, so a newer one minted meanwhile stays.

        Args:
            provider: The stream's credential type.
            grpc_status: The status the provider ended the stream with, or None.
        """
        if grpc_status == UNAUTHENTICATED and provider.token_flow is not None and self.grant is not None:
            provider.token_flow.forget(self.grant)

    async def _upstream_to_engine(self, provider: CredentialType, leaks: Any) -> None:
        """The provider's response to the engine: headers, data and trailers, filtered, as they come."""
        assert self.up is not None
        events = self.up.events(self.up_id)
        while True:
            kind, *rest = await events.get()
            if kind == 'headers':
                headers, ended = rest
                filtered, withheld = self._filter(headers, leaks, response=True)
                # the provider's status is metered whatever the engine gets: a
                # withheld response was answered (the relay's UNAVAILABLE is its
                # grpc_status, _answer). Only a status shaped as one is recorded,
                # never other digits (a numeric key the audit line would carry);
                # the grpc-status is the one the engine is sent (UNKNOWN for no code)
                status = next((v for k, v in headers if k == b':status'), b'0')
                if self.traffic is not None:
                    self.traffic.status = int(status) if _HTTP_STATUS.fullmatch(status) else 0
                    self.traffic.grpc_status = _grpc_status_of(filtered) if ended else None
                if withheld:
                    raise _Refusal(
                        UNAVAILABLE,
                        f'The {provider.name} response was withheld: a header needed to read it held the key '
                        'or was malformed',
                    )
                if ended:
                    self._forget_refused_token(provider, _grpc_status_of(filtered))
                self.answered = True
                self.down.send_headers(self.stream_id, filtered, end=ended)
                if ended:
                    return
            elif kind == 'data':
                data, size, ended = rest
                try:
                    if data:
                        await self.down.send_data(self.stream_id, data)
                        if self.traffic is not None:
                            self.traffic.bytes_in += len(data)
                finally:
                    # sent or not (a cancel while the engine's window is shut),
                    # the item taken from the queue gives the provider its window back
                    self.up.ack(self.up_id, size)
                if ended:
                    self.down.end_stream(self.stream_id)
                    return
            elif kind == 'trailers':
                (headers,) = rest
                filtered, _ = self._filter(headers, leaks, response=False)
                # the status the engine is sent: a grpc-status that is no code went on as UNKNOWN
                if self.traffic is not None:
                    self.traffic.grpc_status = _grpc_status_of(filtered)
                self._forget_refused_token(provider, _grpc_status_of(filtered))
                self.down.send_headers(self.stream_id, filtered, end=True)
                return
            elif kind == 'reset':
                (code,) = rest
                self.down.reset(self.stream_id, code)
                return
            else:  # 'lost': the upstream connection ended under the stream
                if not self.answered:
                    if self.traffic is not None:
                        self.traffic.status = 502
                    raise _Refusal(UNAVAILABLE, f'{provider.name} closed the connection')
                # Its answer under way: trailers of UNAVAILABLE end it, what grpcio reports
                # when a direct channel's connection is lost mid-call (pymilvus retries on
                # it); a reset with CANCEL read as CANCELLED, which no SDK retries
                if self.traffic is not None:
                    self.traffic.grpc_status = UNAVAILABLE
                self.down.send_headers(self.stream_id, _trailers_lost(provider.name), end=True)
                return

    @staticmethod
    def _filter(
        headers: List[Tuple[bytes, bytes]], leaks: Any, *, response: bool
    ) -> Tuple[List[Tuple[bytes, bytes]], bool]:
        """
        A response's headers or trailers as the engine gets them.

        Framing headers are dropped, and the proxy's own marks
        (``x-rr-proxy*``), which only the proxy writes; a header holding a secret is dropped, and
        a ``grpc-message`` holding one is replaced. A response header a body
        cannot be read without that holds one withholds the response.

        The protocol's own status fields are checked as numbers, never
        searched for a secret: a short secret equal to one would otherwise
        take the call's status away. A ``:status`` that is no status
        withholds the response; a ``grpc-status`` that is no code goes on as
        UNKNOWN. Neither can carry anything but its digits.

        Returns:
            (the headers to send, whether the response is withheld).
        """
        kept: List[Tuple[bytes, bytes]] = []
        withheld = False
        for key, value in headers:
            if key in _RESPONSE_DROPPED or (key.startswith(b':') and key != b':status'):
                continue
            # The proxy's own marks (x-rr-proxy, x-rr-proxy-error) are never an upstream's
            if key.lower().startswith(b'x-rr-proxy'):
                continue
            if key == b':status':
                if _HTTP_STATUS.fullmatch(value):
                    kept.append((key, value))
                else:
                    withheld = True
                continue
            if key == b'grpc-status':
                kept.append((key, value if _GRPC_STATUS.fullmatch(value) else str(UNKNOWN).encode('ascii')))
                continue
            if _holds_secret(key, value, leaks):
                if key == b'grpc-message':
                    kept.append((key, _grpc_message("The provider's message was withheld: it held the key")))
                elif response and key in _REPRESENTATION:
                    withheld = True
                continue
            kept.append((key, value))
        return kept, withheld


def _holds_secret(key: bytes, value: bytes, leaks: Any) -> bool:
    """
    Whether a response header or trailer carries the connection's secret, in the form the engine would read it.

    A ``-bin`` value is base64 of bytes (padded or not, gRPC writes it without
    padding), so it is decoded and the bytes are searched as well; a
    ``grpc-message`` is percent-encoded, so it is decoded and searched as
    well. The raw value is always searched.

    Args:
        key: The header's name, lower case.
        value: Its value as received.
        leaks: The connection's secret forms (``http_relay.secret_texts``).

    Returns:
        True when any form holds a secret.
    """
    texts = [value.decode('latin-1')]
    if key.endswith(b'-bin'):
        # gRPC joins several binary values of one key with commas, and a
        # client decodes each member on its own: so is each member here
        for member in (value, *value.split(b',')):
            member = member.strip()
            try:
                texts.append(base64.b64decode(member + b'=' * (-len(member) % 4), altchars=None).decode('latin-1'))
            except (ValueError, TypeError):
                pass
            try:
                texts.append(base64.urlsafe_b64decode(member + b'=' * (-len(member) % 4)).decode('latin-1'))
            except (ValueError, TypeError):
                pass
    elif key == b'grpc-message':
        texts.append(unquote(value.decode('latin-1'), errors='surrogateescape'))
    return any(leaks.found_in(text) for text in texts)


def _grpc_status_of(headers: Iterable[Tuple[bytes, bytes]]) -> Optional[int]:
    """The ``grpc-status`` a header list holds, or None."""
    for key, value in headers:
        if key == b'grpc-status' and value.isdigit():
            return int(value)
    return None


class _Upstream:
    """One HTTP/2 client connection to a provider's origin, owned by one engine connection."""

    def __init__(
        self,
        relay: GrpcRelay,
        origin: str,
        context: Optional[ssl.SSLContext] = None,
        on_idle: Optional[Callable[[], None]] = None,
    ) -> None:
        self.relay = relay
        self.origin = origin
        # Called when its last stream ends while it stays pooled: the owner's
        # pool trims its idle connections past MAX_IDLE_UPSTREAMS then, not
        # only when another one opens (_Downstream._trim_upstreams)
        self.on_idle = on_idle
        # The TLS context it connects with: the relay's own, or a connection's CA's (GrpcRelay.context_for)
        self.context = context or relay.context
        # the streams a provider's GOAWAY lets finish are still read
        self.h2 = _DrainingConnection(
            h2.config.H2Configuration(client_side=True, header_encoding=None, validate_inbound_headers=True)
        )
        self.reader: Optional[asyncio.StreamReader] = None
        self.writer: Optional[asyncio.StreamWriter] = None
        self.window = _Wake()
        self.slots = _Wake()
        self.queues: Dict[int, 'asyncio.Queue[Tuple[Any, ...]]'] = {}
        self.closed = False
        self.retired = False
        self.goaway_id: Optional[int] = None
        self._task: Optional[asyncio.Task] = None
        self._connected = asyncio.Event()
        self._empty = _Burst(MAX_EMPTY_FRAMES, RESET_WINDOW)
        self._writer_closed = False

    @property
    def usable(self) -> bool:
        """Whether new streams may open on it."""
        return not self.closed and not self.retired and self.goaway_id is None

    @property
    def idle(self) -> bool:
        """Whether it is up (its attempt done) and carries no stream: closing it cuts nothing."""
        return self._connected.is_set() and not self.queues

    async def ready(self) -> None:
        """Wait until the connection that another stream opened is up."""
        await self._connected.wait()
        if self.closed:
            raise ConnectionError('the upstream connection ended')

    async def connect(self, timeout: Optional[float] = CONNECT_TIMEOUT) -> None:
        """
        Resolve and check the origin's host, connect to an address that passed, and speak HTTP/2.

        Args:
            timeout: The bound on all of it (the type's connect timeout), a
                tunnel through the operator's proxy included: a proxy that
                takes the connection and never answers CONNECT fails it here.

        Raises:
            DestinationRefused: The host does not resolve, an address is refused,
                or cleartext would reach a public address.
            OSError: No address answered, or the provider did not choose h2.
            asyncio.TimeoutError: It took longer than ``timeout``.
        """
        try:
            await asyncio.wait_for(self._connect(timeout), timeout)
        except BaseException:
            # a stream waiting on this connection (``ready``) must see it failed
            self.closed = True
            if self.writer is not None:
                self.writer.close()
            raise
        finally:
            self._connected.set()

    async def _connect(self, timeout: Optional[float] = CONNECT_TIMEOUT) -> None:
        relay = self.relay
        parts = urlsplit(self.origin)
        host, secure = parts.hostname or '', parts.scheme == 'https'
        port = parts.port or (443 if secure else 80)
        proxy = relay.proxy
        checked: Optional[List[Any]] = None

        # Step 0 (R368, Rod's decision b): where only the operator's proxy resolves
        # public names, its opt-in tunnels a TLS connection by name. What this
        # server can tell it still refuses (check_proxy_name: a metadata name, a
        # name never public, one resolving here to a refused address); a name
        # resolving here meets NO_PROXY's address entries too, and one that
        # goes direct is connected to at the addresses checked, never resolved again
        if proxy is not None and proxy.by_name and secure:
            try:
                ipaddress.ip_address(host)
                literal = True
            except ValueError:
                literal = False
            if not literal and not bypasses(proxy, host, port):
                host, checked = await asyncio.get_running_loop().run_in_executor(
                    None,
                    lambda: check_proxy_name(
                        host,
                        port,
                        extra_refused=relay.extra_refused,
                        resolver=relay.resolver,
                        allow_private=relay.allow_private,
                    ),
                )
                if tunnels_by_name(proxy, host, port, checked):
                    through_proxy(proxy, host, port, None)
                    self.reader, self.writer = await tunnel_streams(proxy, host, port, timeout, relay.roots)
                    await self._tls_in_tunnel(host)
                    await self._speak_h2(host)
                    return

        # Step 1: resolve and check on the worker pool (resolution blocks),
        # unless Step 0's check already did (the same check, on the same resolver)
        loop = asyncio.get_running_loop()
        addresses = (
            list(checked)
            if checked
            else await loop.run_in_executor(
                None,
                lambda: resolve_destination(
                    host,
                    port,
                    extra_refused=relay.extra_refused,
                    resolver=relay.resolver,
                    allow_private=relay.allow_private,
                ),
            )
        )
        if not secure and not all(is_private(address) for address in addresses):
            raise DestinationRefused(
                f'The proxy sends a key to a public address over TLS only, not to http://{host}',
                'the proxy sends a key to a public address over TLS only, not over plain http',
                'plain_http_public',
            )

        # Step 2: connect to a checked address, never to the name again: direct, or
        # through the operator's proxy with CONNECT to that very address (R368)
        # Each address waits at most ADDRESS_TIMEOUT, within what is left of the
        # attempt's bound (A2): a dead one is given up on, the next one tried.
        # The last has no next to make room for: it gets all that is left, so
        # a one-address endpoint has the type's own connect timeout
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout
        failure: Optional[BaseException] = None
        for index, address in enumerate(addresses):
            if deadline is None:
                wait = ADDRESS_TIMEOUT
            elif index == len(addresses) - 1:
                wait = deadline - loop.time()
            else:
                wait = min(ADDRESS_TIMEOUT, deadline - loop.time())
            if wait <= 0:
                break
            tunnelled = through_proxy(proxy, host, port, address)
            try:
                await asyncio.wait_for(self._dial(address, host, port, secure, tunnelled, wait), wait)
                break
            except (OSError, ssl.SSLError, asyncio.TimeoutError) as error:
                # The proxy refusing this address (it could not reach it) tries the
                # next, through the proxy still; any other proxy failure (its
                # credentials, its policy, the proxy not answering) ends the attempt
                if isinstance(error, UpstreamProxyError) and not (
                    isinstance(error, TunnelRefused) and error.status in ADDRESS_REFUSALS
                ):
                    raise
                # an address given up on part way (its TLS, say) leaves nothing open
                if self.writer is not None:
                    self.writer.close()
                self.reader = self.writer = None
                failure = (
                    error
                    if not isinstance(error, asyncio.TimeoutError)
                    else OSError(f'{host} at {address} did not answer in time')
                )
        if self.writer is None:
            raise failure or OSError(f'{host} has no address to connect to')
        await self._speak_h2(host, secure)

    async def _dial(self, address: Any, host: str, port: int, secure: bool, tunnelled: bool, wait: float) -> None:
        """
        One address: direct, or through the operator's proxy with CONNECT to it; TLS when the origin is https.

        Args:
            address: The checked address.
            host: The provider's host, the name TLS checks.
            port: Its port.
            secure: TLS to the provider.
            tunnelled: Through the operator's proxy.
            wait: This address's bound, for the tunnel's own steps.
        """
        relay = self.relay
        if tunnelled:
            self.reader, self.writer = await tunnel_streams(relay.proxy, str(address), port, wait, relay.roots)
            if secure:
                await self._tls_in_tunnel(host)
            return
        self.reader, self.writer = await asyncio.open_connection(
            str(address),
            port,
            ssl=self.context if secure else None,
            server_hostname=host if secure else None,
        )

    async def _tls_in_tunnel(self, host: str) -> None:
        """TLS to the provider inside the proxy's tunnel, naming and verifying its host as a direct connection does."""
        await self.writer.start_tls(self.context, server_hostname=host)

    async def _speak_h2(self, host: str, secure: bool = True) -> None:
        """Check the provider chose h2, then speak HTTP/2 with the relay's limits and start the read loop."""
        if secure:
            ssl_object = self.writer.get_extra_info('ssl_object')
            if ssl_object is None or ssl_object.selected_alpn_protocol() != 'h2':
                self.writer.close()
                raise OSError(f'{host} does not speak HTTP/2')

        # Step 3: HTTP/2, the relay's limits announced, the read loop started
        self.h2.initiate_connection()
        _local_settings(self.h2, streams=MAX_STREAMS)
        self.flush()
        self._task = asyncio.get_running_loop().create_task(self._read())

    async def _read(self) -> None:
        """Dispatch the provider's frames to their streams until the connection ends."""
        assert self.reader is not None
        try:
            while not self.closed:
                data = await self.reader.read(_READ)
                if not data:
                    break
                try:
                    events = self.h2.receive_data(data)
                except h2.exceptions.ProtocolError:
                    break
                for event in events:
                    self._event(event)
                self.flush()
        except (ConnectionError, OSError, ssl.SSLError):
            pass
        finally:
            self._lost()

    def _event(self, event: h2.events.Event) -> None:
        """Act on one event from the provider."""
        if isinstance(event, h2.events.ResponseReceived):
            self._put(event.stream_id, ('headers', event.headers, event.stream_ended is not None))
        elif isinstance(event, h2.events.TrailersReceived):
            self._put(event.stream_id, ('trailers', event.headers))
        elif isinstance(event, h2.events.DataReceived):
            ended = event.stream_ended is not None
            # An empty frame costs no window: never queued, and a burst of them
            # loses the connection, so a provider cannot grow the relay's queues
            if not event.data and not ended:
                # padding still counts against the window: its credit goes back
                self.ack(event.stream_id, event.flow_controlled_length)
                if self._empty.note():
                    self._lost()
                return
            if event.stream_id in self.queues:
                self._put(event.stream_id, ('data', event.data, event.flow_controlled_length, ended))
            else:
                self.ack(event.stream_id, event.flow_controlled_length)
        elif isinstance(event, h2.events.StreamReset):
            self._put(event.stream_id, ('reset', event.error_code))
        elif isinstance(event, (h2.events.WindowUpdated, h2.events.RemoteSettingsChanged)):
            self.window.wake()
            self.slots.wake()
        elif isinstance(event, h2.events.StreamEnded):
            # carried by the headers, data or trailers event it came with
            pass
        elif isinstance(event, h2.events.ConnectionTerminated):
            # A second GOAWAY may only lower the last id; the streams over it
            # are lost, those under it finish, and with none left it closes
            last = event.last_stream_id or 0
            self.goaway_id = last if self.goaway_id is None else min(self.goaway_id, last)
            # a call waiting for a slot sent nothing yet: it goes to a replacement now
            self.slots.wake()
            for stream_id in list(self.queues):
                if stream_id > self.goaway_id:
                    self._put(stream_id, ('lost',))
            if not any(stream_id <= self.goaway_id for stream_id in self.queues):
                self._lost()

    def _put(self, stream_id: int, item: Tuple[Any, ...]) -> None:
        queue = self.queues.get(stream_id)
        if queue is not None:
            queue.put_nowait(item)

    def _lost(self) -> None:
        """The connection ended (or is given up): every stream on it hears so, and its socket is closed."""
        if self.closed and self._writer_closed:
            return
        self.closed = True
        self._connected.set()
        self.window.wake()
        self.slots.wake()
        for stream_id in list(self.queues):
            self._put(stream_id, ('lost',))
        self._close_writer()

    def _close_writer(self) -> None:
        """Close the socket, once."""
        if self.writer is not None and not self._writer_closed:
            self._writer_closed = True
            try:
                self.writer.close()
            except Exception:  # noqa: BLE001 - already gone
                pass

    def retire(self) -> None:
        """Take no new streams; the connection closes when its last stream ends (:meth:`forget`)."""
        self.retired = True
        if not self.queues:
            self._lost()

    def flush(self) -> None:
        """Write what h2 has queued."""
        data = self.h2.data_to_send()
        if data and self.writer is not None and not self.closed:
            try:
                self.writer.write(data)
            except Exception:  # noqa: BLE001 - the transport is gone; the read loop ends
                self._lost()

    async def drain(self) -> None:
        """Wait while the provider reads slower than the relay writes."""
        if self.writer is None or self.closed:
            return
        try:
            await self.writer.drain()
        except (ConnectionError, OSError):
            self._lost()

    async def open_stream(self, headers: List[Tuple[bytes, bytes]]) -> int:
        """
        Open a stream with its headers, waiting for room under the provider's stream cap.

        The stream is this method's until it returns its id: one that fails
        or is cancelled after its headers went (while the write drains) is
        reset and its queue dropped here, since the caller never learns its id.

        Raises:
            _Unopened: The connection stopped taking streams (a GOAWAY, a
                loss) before this one sent anything: a replacement may take it.
            h2.exceptions.ProtocolError: Headers h2 refuses to send.
        """
        while True:
            if not self.usable:
                raise _Unopened('the upstream connection takes no new stream')
            if self.h2.open_outbound_streams < self.h2.remote_settings.max_concurrent_streams:
                break
            await self.slots.wait()
        stream_id = self.h2.get_next_available_stream_id()
        self.queues[stream_id] = asyncio.Queue()
        try:
            self.h2.send_headers(stream_id, headers)
            self.flush()
            await self.drain()
        except BaseException:
            self.reset(stream_id, h2.errors.ErrorCodes.CANCEL)
            self.forget(stream_id)
            raise
        return stream_id

    def events(self, stream_id: int) -> 'asyncio.Queue[Tuple[Any, ...]]':
        """A stream's events from the provider."""
        return self.queues[stream_id]

    async def send_data(self, stream_id: int, data: bytes) -> None:
        """
        Send a stream's data as the provider's windows allow.

        Raises:
            ConnectionError: The connection or the stream ended first.
        """
        view = memoryview(data)
        while view:
            if self.closed:
                raise ConnectionError('the upstream connection ended')
            try:
                room = min(self.h2.local_flow_control_window(stream_id), self.h2.max_outbound_frame_size)
            except (h2.exceptions.StreamClosedError, h2.exceptions.NoSuchStreamError):
                raise ConnectionError('the upstream stream ended') from None
            if room <= 0:
                await self.window.wait()
                continue
            chunk, view = view[:room], view[room:]
            try:
                self.h2.send_data(stream_id, bytes(chunk))
            except (h2.exceptions.StreamClosedError, h2.exceptions.ProtocolError):
                raise ConnectionError('the upstream stream ended') from None
            self.flush()
            await self.drain()

    def end_stream(self, stream_id: int) -> None:
        """End the request's half of a stream."""
        try:
            self.h2.end_stream(stream_id)
        except (h2.exceptions.StreamClosedError, h2.exceptions.ProtocolError):
            return
        self.flush()

    def reset(self, stream_id: int, code: int) -> None:
        """Reset a stream toward the provider, unless it has ended."""
        try:
            self.h2.reset_stream(stream_id, error_code=code)
        except (h2.exceptions.StreamClosedError, h2.exceptions.ProtocolError):
            return
        self.flush()

    def forget(self, stream_id: int) -> None:
        """
        Drop a finished stream's queue; a slot under the cap may be free.

        A retired or GOAWAY'd connection with none left closes; a pooled one
        with none left is idle, so its owner's pool trims its idle connections
        past :data:`MAX_IDLE_UPSTREAMS` (``on_idle``): connections that were
        all carrying streams at the last open do not stay pooled past the
        bound once those streams end.
        """
        queue = self.queues.pop(stream_id, None)
        # DATA delivered but never taken (the engine cancelled): its window
        # goes back, else the connection's shared window shrinks for good
        while queue is not None and not queue.empty():
            item = queue.get_nowait()
            if item[0] == 'data':
                self.ack(stream_id, item[2])
        self.slots.wake()
        if self.queues:
            return
        if self.retired or self.goaway_id is not None:
            self._lost()
        elif self.on_idle is not None and not self.closed:
            self.on_idle()

    def ack(self, stream_id: int, size: int) -> None:
        """Give the provider back window for data the engine has taken (the connection's share for a closed stream too)."""
        if size <= 0 or self.closed:
            return
        try:
            self.h2.acknowledge_received_data(size, stream_id)
        except h2.exceptions.ProtocolError:
            return
        self.flush()

    async def close(self) -> None:
        """End the connection."""
        if self.writer is not None and not self.closed:
            try:
                self.h2.close_connection()
                self.flush()
            except h2.exceptions.ProtocolError:
                pass
        self.closed = True
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except BaseException:  # noqa: BLE001 - its own end
                pass
        self._close_writer()
