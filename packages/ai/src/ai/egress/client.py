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
The engine's side of the egress service: where an engine reaches it, and with what token.

Everything here runs inside an engine:

- :class:`ProxyEndpoints`: where this engine reaches the service's listeners
  and the engine's per-launch token, read from the ``egress`` section of the
  task file (written by the server at launch).
- :func:`set_binding_source`, :func:`current_binding`, :func:`sent_binding`:
  the binding (the request's ``correlationId``) of the work current where a
  call is made.
- :func:`shared_ssl_context`: one TLS context per process. A client that builds
  its own loads the CA bundle every time (measured: 808 KB and 5.4 ms per httpx
  client, against 21 KB and 0.16 ms with a shared context).
- :class:`NodeGateway`: the endpoints, bound. The engine's data server builds
  it from the task file and installs it with ``rocketlib.setNodeGateway``.

The database, vector and graph doors' client (:meth:`NodeGateway.door_request`)
is present but not wired by default: the server opens no doors listener, so
the task file's ``ports`` map is empty, :class:`NodeGateway` accepts it, and
the first door call raises ``DoorError`` before it opens a socket.
"""

from __future__ import annotations

import itertools
import socket
import ssl
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, Mapping, Optional, Tuple


#: The engine runtimes (plan §1.5); the token is the password only under spawn.

from .doors import MAX_FRAME, MAX_HELLO_FRAME, FrameError, decode_message, encode_message, frame_length


RUNTIMES = ('spawn', 'docker', 'k8s')

#: The listeners an engine may reach. ``doors`` is the only one: the other
#: eleven were the removed proxy's, and the service has never written any of
#: them (``service.LISTENERS``). The engine's C++ mirror of this list is gone
#: with that proxy, so this list is read in one place only — the check below,
#: that a task file's ``egress`` section names a listener the gateway knows.
LISTENERS = ('doors',)


class EgressConfigError(ValueError):
    """The task file's ``egress`` section, or a credential's resolved value, is not usable."""


# ==== The binding ================================================================
#
# The binding of the work current where a call is made: the server-minted
# correlationId of the request current there, as the engine's billing sees it
# (the request tree the work is charged to). Work that belongs to no request
# (a node global being built, a listener's own loop, a scan) names the
# explicit none, NO_BINDING.

#: The binding part that names no request: engine-level work. A door's call
#: must name a part, so none is spelled explicitly; the engine's credential
#: fetch has no such constraint and LEAVES THE FIELD OUT instead.
NO_BINDING = '-'


def _no_binding() -> str:
    """The binding source with none installed: no request is ever current."""
    return ''


_binding_source: Callable[[], str] = _no_binding


def set_binding_source(source: Optional[Callable[[], str]]) -> None:
    """
    Install what names the binding of the work current on the calling thread or task.

    The engine's data server installs it (the binding of the request tree current there).

    Args:
        source: Returns the current binding's ``correlationId``, or ``''``; None removes it.
    """
    global _binding_source
    _binding_source = source if source is not None else _no_binding


def current_binding() -> str:
    """
    The binding of the work current on the calling thread or task: its ``correlationId``, or ``''`` for none.

    Returns:
        The binding; ``''`` when no request is current, no source is
        installed, or the source failed.
    """
    try:
        binding = _binding_source()
    except Exception:  # noqa: BLE001 - never fails a call over it: no binding is the strictest answer
        return ''
    return binding if isinstance(binding, str) else ''


def sent_binding() -> str:
    """
    The binding part a call names now: the current binding, or :data:`NO_BINDING`.

    Returns:
        The current binding's ``correlationId``, else ``-``.
    """
    return current_binding() or NO_BINDING


@dataclass(frozen=True)
class ProxyEndpoints:
    """
    Where this engine reaches the egress service, and the proof it presents.

    Attributes:
        runtime: ``spawn``, ``docker`` or ``k8s``.
        host: The service's address as this engine reaches it.
        ports: The port of each listener this engine may use; empty while the
            server opens no listener.
        token: The engine's per-launch token.
        ca: The CA bundle's path under k8s, where the hop is TLS; None elsewhere.
    """

    runtime: str
    host: str
    ports: Mapping[str, int]
    token: str = field(repr=False)
    ca: Optional[str] = None

    @classmethod
    def from_task_file(cls, section: Mapping[str, Any]) -> 'ProxyEndpoints':
        """
        Read the task file's ``egress`` section.

        Args:
            section: ``{runtime, host, ports: {name: port}, token, ca?}``.

        Returns:
            The endpoints.

        Raises:
            EgressConfigError: A field is missing or not usable.
        """
        # Step 1: the fields every runtime has
        try:
            runtime, host, token = section['runtime'], section['host'], section['token']
            ports = dict(section['ports'])
        except (KeyError, TypeError, ValueError) as error:
            raise EgressConfigError(f"The task file's egress section lacks {error}") from None
        if runtime not in RUNTIMES:
            raise EgressConfigError(f'Unknown runtime {runtime!r}')
        if not host or not isinstance(token, str) or not token:
            raise EgressConfigError('The egress section names no proxy host or token')

        # Step 2: every port is a known listener on a real port
        for name, port in ports.items():
            if name not in LISTENERS or not isinstance(port, int) or not 0 < port < 65536:
                raise EgressConfigError(f'Listener {name!r} has no usable port')

        # Step 3: TLS on the hop exactly under k8s
        ca = section.get('ca')
        if (runtime == 'k8s') != bool(ca):
            raise EgressConfigError('A CA bundle is given under k8s, and only there')
        return cls(runtime, host, ports, token, ca)

    @property
    def scheme(self) -> str:
        """``https`` when the hop is TLS (k8s), else ``http``."""
        return 'https' if self.ca else 'http'

    def address(self, listener: str) -> str:
        """
        ``host:port`` of one listener, the host bracketed when it is IPv6.

        Args:
            listener: The listener's name.

        Returns:
            The address.

        Raises:
            EgressConfigError: This engine has no such listener.
        """
        if listener not in self.ports:
            raise EgressConfigError(f'This engine reaches no {listener!r} listener')
        host = f'[{self.host}]' if ':' in self.host else self.host
        return f'{host}:{self.ports[listener]}'


#: The one ALPN list the shared context offers.
SHARED_ALPN = ('http/1.1',)


class _PinnedAlpnContext(ssl.SSLContext):
    """
    A TLS context whose ALPN list is fixed when it is built: a client's later change to it is ignored.

    httpcore sets the ALPN list on the context it is given at every TLS
    connect (``['http/1.1', 'h2']`` for an HTTP/2 client, ``['http/1.1']``
    otherwise). On a context every client shares, an HTTP/2 client's list
    could be the one an HTTP/1.1-only client's handshake offers, and a
    server that picks h2 then gets HTTP/1.1 on an h2 connection. Pinned to
    HTTP/1.1, every client negotiates HTTP/1.1, which every client speaks
    (httpcore uses h2 only when the handshake selected it).
    """

    def set_alpn_protocols(self, alpn_protocols: Iterable[str]) -> None:
        """Ignored: the list stays the one the context was built with."""
        return None


#: The settings ``ssl.create_default_context()`` may give a client context, in
#: the order they are copied (verify_mode before check_hostname, which needs it).
#: Python 3.13 adds VERIFY_X509_PARTIAL_CHAIN and VERIFY_X509_STRICT to
#: verify_flags; copying the factory's values keeps whatever a version sets.
_FACTORY_SETTINGS = (
    'verify_mode',
    'check_hostname',
    'verify_flags',
    'options',
    'minimum_version',
    'maximum_version',
    'post_handshake_auth',
    'hostname_checks_common_name',
    'keylog_filename',
)


def _new_shared_context() -> ssl.SSLContext:
    """
    A context exactly as ``ssl.create_default_context()`` builds one for a client, with its ALPN list pinned.

    The factory's own context is built and each of its settings copied, so the
    shared context never verifies less strictly than the default does on the
    Python running it, whatever that version's factory sets.

    Returns:
        The context: the factory's settings, the system's default CA
        certificates loaded as the factory loads them, ALPN ``http/1.1``.
    """
    factory = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
    context = _PinnedAlpnContext(ssl.PROTOCOL_TLS_CLIENT)
    for name in _FACTORY_SETTINGS:
        if hasattr(factory, name):
            setattr(context, name, getattr(factory, name))
    context.load_default_certs(ssl.Purpose.SERVER_AUTH)
    ssl.SSLContext.set_alpn_protocols(context, list(SHARED_ALPN))
    return context


_ssl_lock = threading.Lock()
_ssl_contexts: Dict[Optional[str], ssl.SSLContext] = {}


def shared_ssl_context(ca: Optional[str] = None) -> ssl.SSLContext:
    """
    The process's one TLS context (per extra CA bundle), built once.

    Its ALPN list is pinned to HTTP/1.1 (:class:`_PinnedAlpnContext`), so the
    clients that share it never change what one another's handshakes offer.

    Args:
        ca: An extra CA bundle to trust (our CA under k8s), or None.

    Returns:
        The context, shared by every client that asks.
    """
    with _ssl_lock:
        context = _ssl_contexts.get(ca)
        if context is None:
            context = _new_shared_context()
            if ca:
                context.load_verify_locations(cafile=ca)
            _ssl_contexts[ca] = context
        return context


#: Seconds a door connection has to connect and say hello.
DOOR_CONNECT_TIMEOUT = 10.0

#: Seconds a door request waits for its reply: past a statement's longest
#: timeout (300 s), a provisioner call and a wait for the service's worker pool.
DOOR_REPLY_TIMEOUT = 900.0


def _door_exception(body: Any) -> Exception:
    """
    The rocketlib exception an error reply's class names (interface §2).

    Args:
        body: The reply body, ``{error: {class, kind?, message}}``.

    Returns:
        ``DoorRefused`` for ``refused`` (its ``kind`` set when the reply names
        one, ``handle_gone`` among them), ``DoorQueryError(message, kind)`` for
        ``query``, ``DoorMemoryError(message, kind)`` (a ``DoorQueryError``)
        for ``memory`` with a kind, ``DoorError`` for anything else. A
        ``memory`` refusal with no kind (a result whose unread pages the
        server could not hold: the operation itself ran) is ``DoorRefused``,
        as it always was: its sentence reaches the person as it is, and no
        kind's meaning (``busy``: nothing ran) is claimed for it.
    """
    from rocketlib.doors import DoorError, DoorMemoryError, DoorQueryError, DoorRefused

    # Step 1: the error, whatever shape the reply has
    error = body.get('error') if isinstance(body, Mapping) else None
    error = error if isinstance(error, Mapping) else {}
    message = str(error.get('message') or 'the doors listener refused the request')
    kind = error.get('kind')

    # Step 2: the class; a memory refusal with a kind is a statement the server's memory held back
    if error.get('class') == 'memory' and isinstance(kind, str) and kind:
        return DoorMemoryError(message, kind)
    if error.get('class') in ('refused', 'memory'):
        refused = DoorRefused(message)
        if isinstance(kind, str) and kind:
            refused.kind = kind
        return refused
    if error.get('class') == 'query':
        return DoorQueryError(message, kind if isinstance(kind, str) and kind else 'query')
    return DoorError(message)


def _door_error(message: str) -> Exception:
    """A transport failure of the doors, as rocketlib's ``DoorError``."""
    from rocketlib.doors import DoorError

    return DoorError(message)


def _recv_exact(sock: socket.socket, count: int) -> bytes:
    """
    Read exactly ``count`` bytes from a socket.

    Raises:
        ConnectionError: The connection ended first.
    """
    parts = []
    while count:
        chunk = sock.recv(min(count, 1 << 20))
        if not chunk:
            raise ConnectionError('the doors listener closed the connection')
        parts.append(chunk)
        count -= len(chunk)
    return b''.join(parts)


def _recv_frame(sock: socket.socket, limit: int) -> Tuple[Dict[str, Any], Optional[bytes]]:
    """
    Read one frame from a socket.

    Raises:
        ConnectionError: The connection ended.
        FrameError: Too long, or not a JSON object.
    """
    length = frame_length(_recv_exact(sock, 4), limit)
    return decode_message(_recv_exact(sock, length))


class _DoorWaiter:
    """One request's wait for its reply, filled by the reader thread."""

    __slots__ = ('done', 'reply', 'failure')

    def __init__(self) -> None:
        """An empty wait."""
        self.done = threading.Event()
        self.reply: Optional[Tuple[Dict[str, Any], Optional[bytes]]] = None
        self.failure = ''


class _DoorConnection:
    """
    One proven connection to the doors listener: its socket, its reader thread and the requests waiting on it.

    Replies are matched to requests by ``seq``, so the node threads of one
    engine share the connection without waiting on one another's statements.
    """

    def __init__(self, sock: socket.socket) -> None:
        """
        Args:
            sock: The socket, its hello already answered.
        """
        self._sock = sock
        self._send = threading.Lock()
        self._lock = threading.Lock()
        self._pending: Dict[int, _DoorWaiter] = {}
        self._seq = itertools.count(1)
        self.alive = True
        threading.Thread(target=self._read, name='rr-doors-reader', daemon=True).start()

    def send(self, command: str, arguments: Mapping[str, Any], data: Optional[bytes]) -> _DoorWaiter:
        """
        Send one request; its reply arrives on the waiter.

        Raises:
            ConnectionError: The connection is dropped, or dropped as it was written.
            FrameError: The request is larger than a frame holds.
            TypeError: An argument JSON cannot hold.
        """
        # Step 1: a seq and a waiter, registered before anything is written
        waiter = _DoorWaiter()
        with self._lock:
            if not self.alive:
                raise ConnectionError('the connection to the doors listener dropped')
            seq = next(self._seq)
            self._pending[seq] = waiter

        # A request that cannot be encoded is never sent: its waiter goes with it, or it would wait on the
        # shared connection until the connection drops
        try:
            frame = encode_message({'seq': seq, 'command': command, 'arguments': dict(arguments)}, data)
        except BaseException:
            self.forget(waiter)
            raise

        # Step 2: the whole frame at once, under the send lock
        try:
            with self._send:
                self._sock.sendall(frame)
        except OSError:
            self.drop('the connection to the doors listener dropped')
            raise ConnectionError('the connection to the doors listener dropped') from None
        return waiter

    def forget(self, waiter: _DoorWaiter) -> None:
        """Stop waiting for a reply that will not be read."""
        with self._lock:
            for seq, pending in list(self._pending.items()):
                if pending is waiter:
                    del self._pending[seq]

    def _read(self) -> None:
        """The reader thread: each reply to its waiter, until the connection ends."""
        try:
            while True:
                header, data = _recv_frame(self._sock, MAX_FRAME)
                with self._lock:
                    waiter = self._pending.pop(header.get('seq'), None)
                if waiter is not None:
                    waiter.reply = (header, data)
                    waiter.done.set()
        except (OSError, ConnectionError, FrameError, ValueError):
            self.drop('the connection to the doors listener dropped')

    def drop(self, why: str) -> None:
        """
        End the connection: every request still waiting fails with ``why``.

        Args:
            why: The sentence the waiting requests fail with.
        """
        with self._lock:
            self.alive = False
            waiting, self._pending = list(self._pending.values()), {}
        for waiter in waiting:
            waiter.failure = why
            waiter.done.set()
        try:
            self._sock.close()
        except OSError:
            pass


class _DoorsLink:
    """
    This engine process's one connection to the server's doors listener, made on first use and again after a drop.

    Thread-safe: nodes call from worker threads. Each request carries its own
    ``seq``; one connection serves every thread at once.
    """

    def __init__(self, endpoints: ProxyEndpoints) -> None:
        """
        Args:
            endpoints: This engine's egress service, from the task file.
        """
        self._endpoints = endpoints
        self._lock = threading.Lock()
        self._connection: Optional[_DoorConnection] = None

    def _connect(self) -> _DoorConnection:
        """
        A proven connection: the current one, or a new one with its hello answered.

        Raises:
            DoorError: This engine has no doors listener, or it cannot be reached.
            DoorRefused: The listener refused this engine's token.
        """
        with self._lock:
            # Step 1: the current connection while it lives
            current = self._connection
            if current is not None and current.alive:
                return current

            # Step 2: the listener's address; an engine without one has no doors (the server opens no doors
            # listener until it is wired, so today every engine is refused here, before a socket is opened)
            endpoints = self._endpoints
            port = endpoints.ports.get('doors')
            if port is None:
                raise _door_error('this engine has no doors: the server opened no doors listener')

            # Step 3: the socket, TLS with our CA under k8s
            try:
                sock = socket.create_connection((endpoints.host, port), timeout=DOOR_CONNECT_TIMEOUT)
                if endpoints.ca:
                    sock = shared_ssl_context(endpoints.ca).wrap_socket(sock, server_hostname=endpoints.host)
            except OSError as error:
                raise _door_error(f'the doors listener cannot be reached: {type(error).__name__}') from None

            # Step 4: the hello with the engine's token, answered before anything else is sent
            try:
                sock.sendall(encode_message({'seq': 0, 'command': 'gw.hello', 'arguments': {'token': endpoints.token}}))
                header, _ = _recv_frame(sock, MAX_HELLO_FRAME)
            except (OSError, ConnectionError, FrameError, ValueError) as error:
                sock.close()
                raise _door_error(f'the doors listener did not answer its hello: {type(error).__name__}') from None
            if not header.get('success'):
                sock.close()
                raise _door_exception(header.get('body'))
            sock.settimeout(None)
            self._connection = _DoorConnection(sock)
            return self._connection

    def exchange(
        self, command: str, arguments: Mapping[str, Any], data: Optional[bytes]
    ) -> Tuple[Dict[str, Any], Optional[bytes]]:
        """
        One request and its reply; an error reply raised as its rocketlib exception.

        A connection found dropped before the request was written is made
        again; one that drops after is not retried, since the request may
        have run.

        Raises:
            DoorError: The transport failed, or the reply is a transport error.
            DoorRefused: A refusal.
            DoorQueryError: The database's failure.
        """
        # Step 1: the request on a live connection; one dropped before the write is made again once
        for attempt in (1, 2):
            connection = self._connect()
            try:
                waiter = connection.send(command, arguments, data)
                break
            except ConnectionError:
                if attempt == 2:
                    raise _door_error('the connection to the doors listener dropped') from None
            except FrameError as error:
                raise _door_error(str(error)) from None

        # Step 2: the reply
        if not waiter.done.wait(DOOR_REPLY_TIMEOUT):
            connection.forget(waiter)
            raise _door_error(f'{command}: the doors listener did not answer in {int(DOOR_REPLY_TIMEOUT)} seconds')
        if waiter.reply is None:
            raise _door_error(waiter.failure or 'the connection to the doors listener dropped')
        header, payload = waiter.reply
        body = header.get('body')
        if not header.get('success'):
            raise _door_exception(body)
        return (body if isinstance(body, dict) else {}), payload

    def request(
        self, command: str, arguments: Mapping[str, Any], data: Optional[bytes]
    ) -> Tuple[Dict[str, Any], Optional[bytes]]:
        """
        One door operation; a paged result read to its last page and returned whole.

        Raises:
            DoorError: The transport failed.
            DoorRefused: A refusal.
            DoorQueryError: The database's failure; ``lost`` when the handle
                is gone before a later page is read (the operation ran, the
                rest of its result is lost), so the door never reopens its
                handle and runs the operation again.
        """
        from rocketlib.doors import HANDLE_GONE, DoorQueryError, DoorRefused

        # Step 1: the operation
        body, payload = self.exchange(command, arguments, data)

        # Step 2: its further pages, until one names no cursor
        cursor = body.pop('cursor', None) if command != 'gw.page' else None
        if cursor:
            rows = list(body.get('rows') or [])
            while cursor:
                try:
                    page, _ = self.exchange(
                        'gw.page',
                        {
                            'correlationId': arguments.get('correlationId', ''),
                            'handle': arguments.get('handle'),
                            'cursor': cursor,
                        },
                        None,
                    )
                except DoorRefused as e:
                    # The operation already ran: a gone handle here is a lost result, never the gone handle
                    # the door reopens for and sends the operation again on
                    if getattr(e, 'kind', None) != HANDLE_GONE:
                        raise
                    raise DoorQueryError(
                        f'{command}: the operation ran, but its handle closed on the server before the rest of '
                        f'its result was read ({e}), and that rest is lost, with any transaction open on the '
                        'handle. Check what is in the database before repeating its work.',
                        'lost',
                    ) from None
                rows.extend(page.get('rows') or [])
                cursor = page.get('cursor')
            body['rows'] = rows
        return body, payload


class NodeGateway:
    """
    This engine's endpoints, as the data server installs them with ``rocketlib.setNodeGateway``.

    Built once per engine process from the task file's ``egress`` section.
    The engine's token stays inside this object. A node's database, vector
    and graph doors send their operations through :meth:`door_request`; the
    server opens no doors listener by default, so the ``ports`` map is empty
    and each such call raises ``DoorError``.
    """

    __slots__ = ('_endpoints', '_doors', '_doors_lock')

    def __init__(self, endpoints: ProxyEndpoints) -> None:
        """
        Args:
            endpoints: This engine's egress service, from the task file.
        """
        self._endpoints = endpoints
        self._doors: Optional[_DoorsLink] = None
        self._doors_lock = threading.Lock()

    def door_request(
        self, command: str, arguments: Mapping[str, Any], data: Optional[bytes] = None
    ) -> Tuple[Dict[str, Any], Optional[bytes]]:
        """
        One door operation over the server's doors listener: what a node's database, vector and graph doors send.

        The engine process holds one connection to the listener, made on the
        first call (its hello carries the engine's token) and again after a
        drop. A paged result is read to its last page and returned whole.
        Safe from any thread.

        Args:
            command: The command (``gw.open``, ``gw.db.execute`` ...).
            arguments: Its arguments (``correlationId``, ``handle`` ...).
            data: Its binary payload, or None.

        Returns:
            The reply body and its binary payload.

        Raises:
            DoorError: No doors listener for this engine (the server opens none
                until it is wired), or the transport failed.
            DoorRefused: A refusal (scope, authorization, a limit, a gone
                handle: its ``kind`` is then ``handle_gone``).
            DoorQueryError: The database refused the operation, by ``kind``.
        """
        with self._doors_lock:
            if self._doors is None:
                self._doors = _DoorsLink(self._endpoints)
            link = self._doors
        return link.request(command, arguments, data)

    @classmethod
    def from_task(cls, task: Mapping[str, Any]) -> Optional['NodeGateway']:
        """
        The gateway a task file names.

        Args:
            task: The whole task file.

        Returns:
            The gateway, or None when the task file has no ``egress`` section
            (the egress service is off, or this runtime is not wired to it yet).

        Raises:
            EgressConfigError: The section is there and not usable.
        """
        # Step 1: no section, no gateway
        section = task.get('egress')
        if section is None:
            return None

        # Step 2: the section, checked field by field
        if not isinstance(section, Mapping):
            raise EgressConfigError("The task file's egress section is not an object")
        return cls(ProxyEndpoints.from_task_file(section))

    def __repr__(self) -> str:
        """The runtime only: the endpoints carry the token."""
        return f'NodeGateway(runtime={self._endpoints.runtime!r})'
