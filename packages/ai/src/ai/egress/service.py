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
The egress service: the one object the server holds (egress proxy plan §2, §3).

:class:`EgressService` assembles the proxy from its parts and gives the server
the few calls it needs:

- :meth:`~EgressService.start` and :meth:`~EgressService.stop`, with the server;
- :meth:`~EgressService.register_engine` at each engine launch, which mints the
  engine's per-launch token, and :meth:`~EgressService.task_file_block`, the
  task file's ``egress`` section carrying it (read in the engine by
  ``ProxyEndpoints.from_task_file``);
- :meth:`~EgressService.revoke_engine` when the engine ends,
  :meth:`~EgressService.forget_control` when a control releases its engine or
  its credentials are resolved again, and :meth:`~EgressService.forget_row`
  when a keyring row is deleted or changed;
- :meth:`~EgressService.credential_value` when a control starts: the value a
  node with a credential finds under ``credential`` in its config.

The proxy it starts runs on a :class:`~ai.egress.core.ProxyCore` (its own
thread, loop and worker pool): an HTTP listener serving the HTTP relay with
the WebSocket relay installed, behind the target guard that keeps it from ever
being a forward proxy (:mod:`ai.egress.target`), and a CONNECT listener for
open egress. Both ask one :class:`~ai.egress.identity.CachedIdentity` over a
:class:`~ai.egress.task_identity.TaskIdentity`. Starting it holds the relays'
libraries' loggers (httpx, httpcore, hpack, grpc and the rest) at WARNING and
redacts what they log (:mod:`ai.egress.http_logs`, R287 follow-up), and starts the WebSocket relay only on an httpcore it was tested with (R287).
Given the server's engines (``engine_of``), it also opens the doors listener
(:mod:`ai.egress.doors.service`, R7 §7.2), whose handles close when the engine's
token is revoked.

Only the spawn runtime is wired: docker and k8s add the address map and, under
k8s, TLS with our CA (plan §2, §3) when they are, and the authority their
engines reach the HTTP listener at to its own (:func:`own_authorities`, R310).
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import secrets
import threading
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Tuple

import httpx

from ai.connections.upstream import create_upstream_client

from .connect import TypeConnectPolicy, connect_handler, default_checker
from .credential_types import CredentialTypes, credential_types
from .core import DEFAULT_WORKERS, ProxyCore, ProxyCoreError
from .doors import pg_gate
from .doors import service as doors_service
from .doors.service import DoorsService
from .grpc_relay import GrpcRelay, upstream_context
from .http_logs import UntestedHttpcore, check_httpcore, quiet_http_logs
from .http_relay import Meter, TlsClients, create_http_app
from .identity import CachedIdentity
from .label import Label
from .login.lane import SERVED_PROTOCOLS, LoginLane
from .trust import http_context, operator_roots
from .upstream_proxy import proxy_settings
from .target import TargetGuard
from .task_identity import AccountStore, BindingOf, Holds, TaskIdentity
from .ws_relay import SocketCuts, install_websocket_relay

#: The listeners this service opens; a configured port is used as is, else the system picks one.
#: The gRPC listener opens only when a served type's transport is grpc, a
#: login-lane listener (postgres, mysql, mariadb) only when a served type speaks
#: its protocol, and the doors listener (R7) only when the server names its engines.
LISTENERS = ('http', 'connect', 'grpc', 'doors', *SERVED_PROTOCOLS)

#: Seconds a grant or an engine's recognition is kept (plan §2: a decrypted key
#: sits in memory for at most 60 s).
IDENTITY_TTL = 60.0

#: Seconds to wait on the proxy's loop for a client to be built or closed, or a cache to change.
_CALL_WAIT = 10.0


def _engine_host(host: str) -> str:
    """
    The address an engine under spawn connects to, for a bind address.

    Engines under spawn run on this machine and the identity refuses any
    connection that is not from loopback, so the bind address must be a
    loopback or an unspecified (wildcard) one; a wildcard is reached at the
    loopback address of its family. Parsed, so every spelling of an address
    (``::0``, ``0:0::0``) is judged alike.

    Args:
        host: The configured bind address.

    Returns:
        The address the task file names.

    Raises:
        ValueError: Any other address: engines would reach it from a
            non-loopback address and every request would be refused.
    """
    if host == 'localhost':
        return host
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        raise ValueError(f'The egress proxy binds a loopback or wildcard address under spawn, not {host!r}') from None
    if address.is_unspecified:
        return '127.0.0.1' if address.version == 4 else '::1'
    if not address.is_loopback:
        raise ValueError(f'The egress proxy binds a loopback or wildcard address under spawn, not {host!r}')
    return host


def own_authorities(engine_host: str, port: int) -> FrozenSet[Tuple[str, int]]:
    """
    The HTTP listener's own authorities under spawn: the only ones an absolute-form target or a Host header may name (R310).

    An explicit set of ``(host, port)`` pairs, never a pattern or an "any
    loopback" test: the engine host (:func:`_engine_host`: the loopback bind
    address itself, or ``127.0.0.1`` / ``::1`` for a wildcard bind) and
    ``localhost``, each at the listener's bound port. docker and k8s are not
    wired to the proxy yet (:meth:`EgressService._reach` raises); when they
    are, the authority their engines reach the proxy at (the forwarded name
    and port) must be added to this set explicitly.

    Args:
        engine_host: The address a spawned engine connects to.
        port: The HTTP listener's bound port (never the configured 0).

    Returns:
        The pairs, hosts lowercased.
    """
    return frozenset((host.lower(), port) for host in (engine_host, 'localhost'))


def _raise_open_files() -> None:
    """
    Raise this process's soft open-file limit to its hard one, where there is one to raise (POSIX).

    The login lane holds up to ``MAX_PENDING_LOGINS`` connections still
    proving their engine, plus every session's two sockets: a default soft
    limit of 1024 would be met long before the hard one. Best effort: a limit
    that cannot be raised is left as it is, and Windows has none to raise.
    """
    try:
        import resource
    except ImportError:
        return
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        # An unlimited hard limit is not a value setrlimit takes everywhere (macOS): a large finite one is
        target = hard if hard != resource.RLIM_INFINITY else max(soft, 1 << 20)
        if soft != resource.RLIM_INFINITY and soft < target:
            resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
    except (ValueError, OSError):
        pass


def _terminator(protocol: str, lane: LoginLane) -> Any:
    """
    The terminator a login-lane listener runs: its ``handle(reader, writer)`` serves each connection.

    Args:
        protocol: One of :data:`SERVED_PROTOCOLS`.
        lane: The lane its logins are checked by.

    Returns:
        The terminator.
    """
    if protocol == 'postgres':
        from .login.postgres import PostgresTerminator

        return PostgresTerminator(lane)
    from .login.mysql import MySqlTerminator

    return MySqlTerminator(lane, flavor=protocol)


_log = logging.getLogger(__name__)

#: Why the doors do not open when the service is started from no running loop: they decide on the server's loop.
DOORS_NEED_THE_SERVER_LOOP = "the doors decide on the server's loop: start the egress service from it"


def _refused_ranges(ranges: Iterable[str]) -> Tuple[str, ...]:
    """
    The cluster's own ranges, each checked as a CIDR block.

    Args:
        ranges: The ranges as configured (``10.0.0.0/8``, ``fd00::/8``).

    Returns:
        Each range in its canonical form.

    Raises:
        ValueError: A range is not text, or not a network: a block with host
            bits set (``10.0.0.5/8``) is refused as the typo it likely is.
    """
    if isinstance(ranges, str):
        raise ValueError('The refused ranges are a list of CIDR blocks, not one text')
    try:
        blocks = list(ranges)
    except TypeError:
        raise ValueError(f'The refused ranges are a list of CIDR blocks, not {type(ranges).__name__}') from None
    checked = []
    for block in blocks:
        if not isinstance(block, str):
            raise ValueError(f'A refused range is a CIDR block written as text, not {type(block).__name__}')
        try:
            checked.append(str(ipaddress.ip_network(block.strip(), strict=True)))
        except ValueError:
            raise ValueError(f'The refused range {block!r} is not a CIDR block (such as 10.0.0.0/8)') from None
    return tuple(checked)


def _logged(fn: Callable[..., None], *args: Any) -> None:
    """
    Run a queued cache change on the proxy's loop, logging a failure by its type alone.

    Its caller has returned (``_on_proxy_loop(..., wait=False)``), so there is
    no one to raise to; the type is logged, never the message, which could
    quote what the change was holding.

    Args:
        fn: The change.
        *args: Its arguments.
    """
    try:
        fn(*args)
    except Exception as error:  # noqa: BLE001 - logged; the loop runs on
        _log.error('A queued egress cache change failed: %s', type(error).__name__)


class EgressService:
    """The egress proxy as the server runs it: listeners, identity and engine tokens."""

    def __init__(
        self,
        *,
        holds: Holds,
        binding: Optional[BindingOf] = None,
        accounts: Optional[AccountStore] = None,
        types: Optional[CredentialTypes] = None,
        host: str = '127.0.0.1',
        ports: Optional[Mapping[str, int]] = None,
        workers: int = DEFAULT_WORKERS,
        meter: Optional[Meter] = None,
        allow_private: bool = False,
        hosted: bool = False,
        extra_refused: Iterable[str] = (),
        engine_of: Optional[Callable[[str], Any]] = None,
    ) -> None:
        """
        Args:
            holds: ``holds(engine_id, control_id)``: whether that engine holds
                that control now. It runs on the proxy's loop, so it must not
                block and must be safe to call from the proxy's thread.
            binding: ``binding(engine_id, correlation_id)``: the id of the
                control a binding of that engine works for now, or None
                (R396; ``TaskIdentity``). Under the same rules as ``holds``.
                The server always passes it; None checks no binding.
            accounts: The account store (the keyring), or None until it exists;
                without one every label is refused.
            types: The credential types: where each one's credential goes and
                what it allows. The engine's when None, read once, here.
            host: The address the listeners bind. Under spawn engines connect
                from this machine, so it is a loopback or a wildcard address.
            ports: A port per listener (``http``, ``connect``); a listener not
                named gets one the system picks.
            workers: The proxy's worker pool size, for calls that block.
            meter: Called once per HTTP request sent on, when its response ends
                or the upstream could not be reached, on the proxy's thread
                (``http_relay.Meter``).
            allow_private: Let a connection reach loopback and the private
                ranges (a local model server, a Qdrant on the LAN): where the
                workspace's doors allow it. Off, every upstream is a public
                address, and an HTTP or WebSocket upstream is reached over
                TLS. A database login follows the connection's ``sslmode``
                instead, unless ``hosted`` requires ``verify-full`` for a
                public address. Link-local and metadata addresses are refused
                either way.
            hosted: True on the hosted server: the login lane reaches a public
                database over ``verify-full`` TLS only, whatever the connection's
                ``sslmode`` says (R75), and so does a door's PostgreSQL gate
                (:func:`~ai.egress.doors.pg_gate.set_hosted`).
            extra_refused: The cluster's own ranges (its pods and services),
                as CIDR blocks: refused as an upstream address on every lane
                (the HTTP and WebSocket relays, the CONNECT listener and the
                login lane) even where private addresses are allowed (R98
                item 32). The hosted server passes them.
            engine_of: The ``TaskEngine`` of an engine launch's id (the id
                ``register_engine`` was given), or None once it ended; called
                on the server's loop. With it the doors listener (R7 §7.2)
                opens, its handles decided on the loop ``start`` is called
                from; without it there is none, and an engine's task file
                names no ``doors`` port.

        Raises:
            ValueError: ``ports`` names a listener this service does not open,
                ``host`` is neither a loopback nor a wildcard address, or a
                range in ``extra_refused`` is not a CIDR block.
        """
        # Step 1: only the listeners this service opens may be configured
        configured = dict(ports or {})
        unknown = sorted(set(configured) - set(LISTENERS))
        if unknown:
            raise ValueError(f'The egress service opens only {", ".join(LISTENERS)}, not {", ".join(unknown)}')

        self._types = types if types is not None else credential_types()
        self._allow_private = allow_private
        self._hosted = hosted
        # Checked here like the host: a range that does not parse is a proxy
        # that does not start, never one that refuses less than it was told to
        self._extra_refused = _refused_ranges(extra_refused)
        self._host = host
        # Checked here, so a bad setting is a proxy that does not start (the
        # server logs it), not one whose every engine request gets a 401
        self._engine_host = _engine_host(host)
        self._configured = {name: int(configured.get(name, 0)) for name in LISTENERS}
        self._workers = workers
        self._meter = meter

        # Step 2: the identity exists before the proxy starts, so an engine can
        # be registered whenever the server launches one
        self._tasks = TaskIdentity(holds=holds, binding=binding, accounts=accounts)
        self._identity = CachedIdentity(self._tasks, ttl=IDENTITY_TTL)

        # Step 3: what start() builds; start, stop and the cache calls from the
        # server's thread take the lock, so none of them meets a half-stopped core
        self._lifecycle = threading.Lock()
        self._core: Optional[ProxyCore] = None
        self._clients: Tuple[httpx.AsyncClient, ...] = ()
        self._ports: Dict[str, int] = {}
        self._sweeper: Optional[asyncio.Task] = None
        self._lane: Optional[LoginLane] = None
        self._grpc: Optional[GrpcRelay] = None
        self._tls_clients: Optional[TlsClients] = None
        # The WebSocket relay's sockets whose key went in the handshake, so a cut closes them (R328)
        self._sockets: Optional[SocketCuts] = None
        # The doors listener (R7): its service and its idle sweep, when the server names its engines
        self._engine_of = engine_of
        self._doors: Optional[DoorsService] = None
        self._doors_sweeper: Optional[asyncio.Task] = None

    # ==== Lifecycle ===================================================================

    def start(self) -> None:
        """
        Start the proxy, and return once both listeners accept.

        Raises:
            ProxyCoreError: Already started, or a listener could not start; on
                a failure everything already started is stopped again.
            OperatorBundleError: RR_EGRESS_CA_BUNDLE names a path that does not
                load (``trust.operator_roots``); nothing is started.
        """
        with self._lifecycle:
            # Step 1: one start per service
            if self._core is not None:
                raise ProxyCoreError('The egress service is already started')
            # The operator's CA bundles, read once: every upstream context trusts them beside its own roots
            roots = operator_roots()
            # The operator's outbound proxy (R368), read once: every upstream connection goes through it,
            # on a hosted server too (Rod's decision a, upstream_proxy.HONOURED_WHEN_HOSTED)
            proxy = proxy_settings()
            # The loop the server starts the proxy from: where the doors decide on bindings and the account
            try:
                server_loop: Optional[asyncio.AbstractEventLoop] = asyncio.get_running_loop()
            except RuntimeError:
                server_loop = None
            core = self._core = ProxyCore(workers=self._workers, name='egress')
            _raise_open_files()

            try:
                # httpx, httpcore and hpack log the upstream requests' URLs and
                # headers, which hold the keys the relays write: each library
                # the relays use is held at WARNING, and what it logs at any
                # level is redacted (R287 follow-up)
                quiet_http_logs()
                core.start()

                # Step 2: the upstream clients, built on the proxy's loop where
                # they are used: HTTP/2 for the HTTP relay, HTTP/1.1 for the
                # WebSocket relay (an upgrade needs HTTP/1.1). Each checks the
                # address it connects to: a connection may name its own origin
                async def make_clients() -> Tuple[httpx.AsyncClient, httpx.AsyncClient]:
                    private, refused = self._allow_private, self._extra_refused
                    # each its own context (httpcore sets its ALPN on the context as it connects)
                    return (
                        create_upstream_client(
                            public_only=True,
                            allow_private=private,
                            extra_refused=refused,
                            verify=http_context(roots),
                            proxy=proxy,
                            roots=roots,
                        ),
                        create_upstream_client(
                            http2=False,
                            public_only=True,
                            allow_private=private,
                            extra_refused=refused,
                            verify=http_context(roots),
                            proxy=proxy,
                            roots=roots,
                        ),
                    )

                http_client, ws_client = core.call(make_clients(), _CALL_WAIT)
                self._clients = (http_client, ws_client)

                # The cache's sweeper: an idle proxy still drops each decrypted
                # key at its expiry, not when the next request happens to come
                async def start_sweeper() -> asyncio.Task:
                    return asyncio.get_running_loop().create_task(self._identity.sweep_forever())

                self._sweeper = core.call(start_sweeper(), _CALL_WAIT)

                # Step 3: the HTTP listener, the HTTP and WebSocket relays on one
                # app behind the target guard (R310). Its own authorities are
                # given once the listener is bound, since only then is its port
                # known; until then every absolute-form target and Host is refused
                # A connection with its own CA, or the check off (O7), gets a client
                # with the shared one's settings and its own TLS context
                def tls_factory(verify: Any) -> httpx.AsyncClient:
                    return create_upstream_client(
                        public_only=True,
                        allow_private=self._allow_private,
                        extra_refused=self._extra_refused,
                        verify=verify,
                        proxy=proxy,
                        roots=roots,
                    )

                # Kept, so a connection's Test uses the same clients (R344 group 4b)
                tls_clients = self._tls_clients = TlsClients(http_client, tls_factory, roots)
                app = create_http_app(
                    identity=self._identity,
                    types=self._types,
                    client=http_client,
                    meter=self._meter,
                    tls_clients=tls_clients,
                )
                sockets = self._sockets = SocketCuts()
                # The WebSocket relay keeps no copy of a handshake key only
                # through httpcore's internals (R287): on a version it was not
                # tested with it is not started, and says why, rather than
                # relaying sockets that may hold the key for their life. The
                # HTTP relay does not depend on them and starts either way
                try:
                    check_httpcore()
                except UntestedHttpcore as untested:
                    _log.error('%s', untested)
                else:
                    install_websocket_relay(
                        app, identity=self._identity, types=self._types, client=ws_client, cuts=sockets
                    )
                guard = TargetGuard(app)
                http = core.add_http_app('http', guard, self._host, self._configured['http'])
                guard.allow(own_authorities(self._engine_host, http.port))

                # Step 4: the CONNECT listener for open egress, under the default
                # policy until E8 wires each org's own
                handler = connect_handler(
                    identity=self._identity,
                    # a label whose connection lists its hosts reaches those only (R295); any
                    # other request under the default policy until E8 wires each org's own
                    policy=TypeConnectPolicy(self._identity, self._types),
                    checker=default_checker(self._extra_refused),
                    # the operator's own proxy, as the nodes' libraries honoured it (R368)
                    proxy=proxy,
                    http_proxy=proxy_settings(for_scheme='http'),
                    roots=roots,
                    extra_refused=self._extra_refused,
                )
                connect = core.add_tcp_listener('connect', handler, self._host, self._configured['connect'])

                # Step 5: the gRPC listener (E4), when a served type speaks gRPC:
                # HTTP/2 end to end, loopback peers only, the key in each
                # stream's metadata; a token flow mints with the HTTP client
                grpc_port: Dict[str, int] = {}
                if any(ctype.transport == 'grpc' for ctype in self._types):
                    relay = self._grpc = GrpcRelay(
                        identity=self._identity,
                        types=self._types,
                        flow_client=http_client,
                        meter=self._meter,
                        allow_private=self._allow_private,
                        # the cluster's own ranges, refused as on every other lane (R98 item 32)
                        extra_refused=self._extra_refused,
                        # the system's roots and the operator's bundles; a connection's CA beside them
                        context=upstream_context(roots=roots),
                        roots=roots,
                        proxy=proxy,
                    )
                    grpc_port['grpc'] = core.add_tcp_listener(
                        'grpc',
                        relay.handle,
                        '127.0.0.1' if self._host == 'localhost' else self._host,
                        self._configured['grpc'],
                    ).port

                # Step 6: the login lane (E6): one listener per protocol a served
                # login type speaks, each with its terminator. `localhost` is
                # bound as 127.0.0.1, the address the login client dials for it:
                # bound by name, IPv4 and IPv6 could each get a port of their own
                lane = self._lane = LoginLane(
                    self._identity,
                    self._types,
                    allow_private=self._allow_private,
                    hosted=self._hosted,
                    extra_refused=self._extra_refused,
                    # the operator's bundles trusted beside the system's; never its proxy (LoginLane's docstring)
                    roots=roots,
                )
                login_host = '127.0.0.1' if self._host == 'localhost' else self._host
                logins = {}
                for protocol in self._login_protocols():
                    terminator = _terminator(protocol, lane)
                    logins[protocol] = core.add_tcp_listener(
                        protocol, terminator.handle, login_host, self._configured[protocol]
                    )

                # Step 7: the doors listener (R7 §7.2), when the server names its
                # engines: the token proven by the same identity, the handles
                # decided on the server's loop, their backends on the worker
                # pool; its idle sweep on the proxy's loop, and the server's
                # end calls (doors.service.end_binding / end_engine) reach it
                doors_port: Dict[str, int] = {}
                if self._engine_of is not None:
                    # The doors decide on bindings and ask the account on the server's loop: started from no loop,
                    # they would decide on the proxy's thread instead, so they do not open
                    if server_loop is None:
                        raise ProxyCoreError(DOORS_NEED_THE_SERVER_LOOP)
                    doors = self._doors = DoorsService(
                        identity=self._identity, engine_of=self._engine_of, server_loop=server_loop
                    )
                    # A door's PostgreSQL gate reaches a public database as the login lane does: verify-full on
                    # the hosted server, whatever its DSN's sslmode (R75). Said once the doors exist, so a
                    # failure building them leaves nothing said (the gate keeps the hosted rule)
                    pg_gate.set_hosted(self._hosted)
                    doors_port['doors'] = core.add_tcp_listener(
                        'doors', doors.serve, login_host, self._configured['doors']
                    ).port

                    async def start_doors_sweeper() -> asyncio.Task:
                        return asyncio.get_running_loop().create_task(doors.sweep_forever())

                    self._doors_sweeper = core.call(start_doors_sweeper(), _CALL_WAIT)
                    doors_service.install(doors, core.loop)
            except BaseException:
                self._shutdown()
                raise
            self._ports = {
                'http': http.port,
                'connect': connect.port,
                **grpc_port,
                **doors_port,
                **{protocol: listener.port for protocol, listener in logins.items()},
            }

    def _login_protocols(self) -> Tuple[str, ...]:
        """The login-lane protocols a served credential type speaks, in :data:`SERVED_PROTOCOLS` order."""
        spoken = {getattr(ctype, 'protocol', None) for ctype in self._types}
        return tuple(protocol for protocol in SERVED_PROTOCOLS if protocol in spoken)

    def stop(self) -> None:
        """Close the upstream clients and stop the proxy. Safe to call twice, or before start."""
        with self._lifecycle:
            self._shutdown()

    def _shutdown(self) -> None:
        """Close the clients, then stop the core; the caller holds the lifecycle lock."""
        # Step 1: nothing running
        core, clients, sweeper, tls_clients = self._core, self._clients, self._sweeper, self._tls_clients
        doors, doors_sweeper = self._doors, self._doors_sweeper
        self._core, self._clients, self._ports, self._sweeper = None, (), {}, None
        self._lane, self._grpc, self._sockets, self._tls_clients = None, None, None, None
        self._doors, self._doors_sweeper = None, None
        if doors is not None:
            doors_service.install(None)
            # Not said again: a gate opened after the stop takes the hosted rule (fails closed)
            pg_gate.set_hosted(None)
        if core is None:
            return

        # Step 2: the sweepers, cancelled on their own loop before the loop stops
        if sweeper is not None:
            core.call_soon(sweeper.cancel)
        if doors_sweeper is not None:
            core.call_soon(doors_sweeper.cancel)

        # Step 2b: every door handle closed, rolling back, before the pool goes; a close that fails or runs past
        # its wait is logged (the stop goes on: the handles' connections end with the pool)
        if doors is not None:
            try:
                core.call(doors.aclose(), _CALL_WAIT)
            except Exception as error:  # noqa: BLE001 - its type is logged; the stop goes on
                _log.warning('The doors did not close every handle at the stop: %s', type(error).__name__)

        # Step 3: the clients, so a long stream still open ends now
        # rather than holding the listener's close for its full wait: the
        # shared ones, and each connection's own CA's or with the check off (O7)
        for client in clients:
            try:
                core.call(client.aclose(), _CALL_WAIT)
            except Exception:
                pass
        if tls_clients is not None:
            try:
                core.call(tls_clients.aclose(), _CALL_WAIT)
            except Exception:
                pass
        core.stop()

        # Step 4: nothing reads the cache now; a stopped service that is still
        # referenced must not keep a decrypted key in it
        self._identity.clear()

    @property
    def ports(self) -> Dict[str, int]:
        """
        The bound port of each listener: ``{'http': n, 'connect': n}``.

        Raises:
            ProxyCoreError: The service is not running.
        """
        ports = self._ports
        if not ports:
            raise ProxyCoreError('The egress service is not running')
        return dict(ports)

    # ==== Engines and controls ========================================================

    def register_engine(self, engine_id: str) -> str:
        """
        Mint an engine's per-launch token; registering an engine again replaces its token.

        Only the token's digest is kept. The token itself goes into the
        engine's task file (:meth:`task_file_block`) and nowhere else.

        Args:
            engine_id: The engine's id.

        Returns:
            The token.
        """
        # Step 1: 32 random bytes, URL-safe, since they travel in a header
        token = secrets.token_urlsafe(32)

        # Step 2: the table first, then the cache: in the other order a request
        # between the two could put the old token's recognition back
        if self._tasks.register(engine_id, token):
            self._on_proxy_loop(self._identity.forget_engine, engine_id)
        return token

    def revoke_engine(self, engine_id: str) -> None:
        """
        Refuse an engine's token from now on, and drop everything cached for it.

        When this returns, a request with that token is refused.

        Args:
            engine_id: The engine's id.
        """
        # The table first, then the cache, for the reason in register_engine;
        # then the engine's open database sessions and gRPC connections, cut on the proxy's loop
        self._tasks.revoke(engine_id)
        self._on_proxy_loop(self._withdraw, 'engine', engine_id)

    def forget_control(self, control_id: str) -> None:
        """
        Drop every cached grant of a control, so its next request asks again.

        The server calls it when the control releases its engine or its
        accounts change. Its open database sessions on the login lane are cut
        too (E6), and its open gRPC streams reset (E4): a released hold or a
        changed account must not keep a login or a stream on a key it no
        longer has.

        It queues the change on the proxy's loop and returns without waiting
        (R98 item 30): every hold release and spec change calls it from the
        server's loop, which must not stall for up to ``_CALL_WAIT`` on a
        busy proxy (no deadlock was possible; nothing on the proxy's loop
        waits on the server's). The order still holds. The change is queued
        before this returns, at the back of the loop's ready queue, so the
        loop runs it before anything that reaches it afterwards: a request,
        a frame or a login that arrives once this has returned finds the
        cache emptied, misses it, and is asked ``holds`` again.

        What it does not stop is what is already under way: work the loop
        had queued runs first, and a grant served from the cache there is
        served after ``holds`` and ``binding`` are asked (a cache hit asks
        both, R396, before it serves), so a changed account's grant can serve
        in it.
        That window is the one the waiting form had too (the loop ran its
        queued work before the change then as well); only the caller no
        longer waits through it. An HTTP request that already holds its grant
        runs to its end, as before: nothing cancels an HTTP relay in flight.
        A gRPC stream on the control IS reset, even one still waiting on its
        grant lookup (E4). A login session is cut, or refused at ``track`` by
        the lane's epoch. A lookup in flight across the change is served to
        its HTTP request but not kept.

        If the service stops before the loop gets to the change, the sessions
        end with the listeners instead (the lane is gone by then).

        Args:
            control_id: The control's id (``=control/<hex>``).
        """
        self._on_proxy_loop(self._withdraw, 'control', control_id, wait=False)

    def _withdraw(self, kind: str, key: str) -> None:
        """
        Drop what the cache holds for one engine or control, then cut its login lane sessions, gRPC streams and handshake-key WebSockets, on the proxy's loop.

        All of it happens in this one call: a caller that times out waiting on
        the loop leaves it queued, and when it runs it cuts the sessions and
        streams as well, so the cache is never emptied while an authenticated
        session or stream relays on.

        Args:
            kind: ``engine`` or ``control``.
            key: The engine's or the control's id.
        """
        # Step 1: the cache, so the next request or login asks again
        if kind == 'engine':
            self._identity.forget_engine(key)
        else:
            self._identity.forget_control(key)

        # Step 2: the open database sessions
        lane = self._lane
        if lane is not None:
            if kind == 'engine':
                lane.close_engine(key)
            else:
                lane.close_control(key)

        # Step 3: the gRPC relay's connections of an engine, or a control's streams
        relay = self._grpc
        if relay is not None:
            if kind == 'engine':
                relay.close_engine(key)
            else:
                relay.close_control(key)

        # Step 4: the WebSocket relay's sockets whose key went in the handshake (R328)
        sockets = self._sockets
        if sockets is not None:
            if kind == 'engine':
                sockets.close_engine(key)
            else:
                sockets.close_control(key)

        # Step 5: a revoked engine's door handles close, rolling back, and its doors connections drop (R7)
        doors = self._doors
        if doors is not None and kind == 'engine':
            doors.end_engine_now(key)

    def forget_row(self, row_id: str) -> None:
        """
        Drop everything the proxy kept from one keyring row, which was deleted or whose secret, fields, scopes or status changed.

        The server calls it after the keyring's write (``rrext_credentials``
        ``delete`` and ``update``). The row's cached grants go, so its next
        request reads the row as it is now (a deleted one is refused); each
        token flow drops the tokens, refusals and loaded keys it kept for the
        row; and the row's open database sessions on the login lane are cut,
        a login in progress on it refused at ``track``; and its gRPC streams
        are reset.

        It waits until the change is done on the proxy's loop, as
        :meth:`revoke_engine` does: when it returns, the row's old secret
        serves no new request.

        Args:
            row_id: The row's id; an empty one does nothing.

        Raises:
            TimeoutError: The proxy's loop did not run the change in time; it
                still runs when the loop gets to it.
        """
        if not row_id:
            return
        self._on_proxy_loop(self._withdraw_row, row_id)

    def _withdraw_row(self, row_id: str) -> None:
        """
        Drop a keyring row's cached grants, its flows' tokens, its login lane sessions and its gRPC streams, on the proxy's loop.

        All of it happens in this one call, for the reason in :meth:`_withdraw`.
        Each step runs whatever an earlier one raised, so one failing never
        leaves a session or a stream on the row relaying; the first failure
        is raised once all have run.

        Args:
            row_id: The row's id.

        Raises:
            Exception: The first step that failed, after the others ran.
        """
        failures: List[BaseException] = []

        def step(fn: Callable[..., None], *args: Any) -> None:
            try:
                fn(*args)
            except Exception as error:  # noqa: BLE001 - raised after the other steps
                failures.append(error)

        # Step 1: the cache, so the row's next request or login reads the row again
        step(self._identity.forget_row, row_id)

        # Step 2: each token flow a served type mints with, once: types may share one
        seen = set()
        for ctype in self._types:
            flow = getattr(ctype, 'token_flow', None)
            if flow is None or id(flow) in seen:
                continue
            seen.add(id(flow))
            step(flow.forget_row, row_id)

        # Step 3: the open database sessions
        lane = self._lane
        if lane is not None:
            step(lane.close_row, row_id)

        # Step 4: the gRPC streams relaying on the row's key
        relay = self._grpc
        if relay is not None:
            step(relay.close_row, row_id)

        # Step 5: the WebSocket relay's sockets on the row's key (R328)
        sockets = self._sockets
        if sockets is not None:
            step(sockets.close_row, row_id)

        if failures:
            raise failures[0]

    async def test_connection(
        self,
        provider: str,
        row_id: str,
        targets: Sequence[str] = (),
        *,
        listing: bool = False,
        audit: Callable[[str], None] = lambda _line: None,
        release: Callable[[], None] = lambda: None,
        needs: Sequence[str] = (),
    ) -> Dict[str, Any]:
        """
        Run a connection's Test on the proxy's loop, with the listener's upstream client and TLS clients (R344 group 4b).

        Awaited from the server's loop. See :func:`~ai.egress.connection_test.run_connection_test`.

        Args:
            provider: The connection's credential type.
            row_id: Its keyring row.
            targets: The targets a scoped test is run for.
            listing: Run the type's ``testList``.
            audit: Where each request's audit line goes, marked as a test.
            release: Called exactly once on the server's loop, when the Test
                no longer holds the connection: as it ends, or, when a gRPC
                call's worker thread outlives it (its time ran out, or the
                Test was cancelled), once the last such thread has ended. The
                caller releases its one-at-a-time guard there (R357).
            needs: What the node the Test runs for needs of its database
                (``pgvector``); none for a connection's own Test.

        Returns:
            The Test's answer.

        Raises:
            ProxyCoreError: The service is not running.
            ValueError: The proxy serves no such type.
        """
        from .connection_test import row_grants, run_connection_test

        server_loop = asyncio.get_running_loop()
        core, clients = self._core, self._clients
        if core is None or clients is None:
            release()
            raise ProxyCoreError('The egress proxy is not running')
        ctype = self._types.get(provider)
        if ctype is None:
            release()
            raise ValueError(f'The egress proxy knows no {provider!r} credential type')

        # A gRPC test's relay is made as the listener's is: the same upstream TLS, destinations and token flow
        served = self._grpc
        grpc_relay = None
        if served is not None:

            def grpc_relay(identity: Any, types: CredentialTypes, meter: Meter) -> GrpcRelay:
                return GrpcRelay(
                    identity=identity,
                    types=types,
                    flow_client=served.flow_client,
                    meter=meter,
                    allow_private=served.allow_private,
                    extra_refused=served.extra_refused,
                    resolver=served.resolver,
                    context=served.context,
                    roots=served.roots,
                    proxy=served.proxy,
                )

        async def guarded() -> Dict[str, Any]:
            # On the proxy's loop: the Test, then the release, once every worker it left has ended
            lingering: List['asyncio.Future[Any]'] = []
            try:
                return await run_connection_test(
                    ctype,
                    targets,
                    grant_for=row_grants(ctype, row_id),
                    client=clients[0],
                    tls_clients=self._tls_clients,
                    grpc_relay=grpc_relay,
                    listing=listing,
                    audit=audit,
                    linger=lingering.append,
                    lane=self._lane,
                    needs=needs,
                )
            finally:
                left = [worker for worker in lingering if not worker.done()]
                if not left:
                    server_loop.call_soon_threadsafe(release)
                else:
                    remaining = [len(left)]

                    def ended(_worker: Any) -> None:
                        remaining[0] -= 1
                        if remaining[0] == 0:
                            server_loop.call_soon_threadsafe(release)

                    for worker in left:
                        worker.add_done_callback(ended)

        try:
            pending = asyncio.run_coroutine_threadsafe(guarded(), core.loop)
        except BaseException:
            release()
            raise
        return await asyncio.wrap_future(pending)

    def task_file_block(self, token: str, runtime: str = 'spawn') -> Dict[str, Any]:
        """
        The task file's ``egress`` section for one engine, as ``ProxyEndpoints.from_task_file`` reads it.

        Args:
            token: The engine's token, from :meth:`register_engine`.
            runtime: The engine's runtime.

        Returns:
            ``{'runtime', 'host', 'ports', 'token'}``.

        Raises:
            ValueError: A runtime other than spawn: docker and k8s are not
                wired to the egress proxy yet.
            ProxyCoreError: The service is not running.
        """
        host, ports = self._reach(runtime)
        return {'runtime': runtime, 'host': host, 'ports': ports, 'token': token}

    def credential_value(
        self, control_id: str, node_id: str, provider: str, scopes: Iterable[str] = (), runtime: str = 'spawn'
    ) -> Dict[str, Any]:
        """
        The resolved value of one node's credential: what its config carries under ``credential`` (plan §4).

        Computed here, from the credential types and the address an engine of
        ``runtime`` reaches the proxy at, so the engine needs no table of its
        own. It names the control, so a node with a credential gets an IGlobal
        of its own control: the global key hashes it.

        Args:
            control_id: The control the node runs under (``=control/<hex>``).
            node_id: The node's id: the label's account part.
            provider: The credential type.
            scopes: The node's scope names, resolved from its declaration:
                short names, which its label carries. A target read from the
                node's config (a collection's) is never one; the server keeps
                those on the control, for the type's rules.
            runtime: The engine's runtime.

        Returns:
            ``{node, control, url, host, port, user, verify, scopes}``:
            ``url`` is the proxy's ``/h/<type>`` path with the type's
            client base; ``host`` and ``port`` the HTTP listener; ``user`` is
            empty; ``verify`` is None, since the hop under spawn is plain
            loopback (under k8s it will be the CA bundle's path). For a login
            type (E6) instead ``{node, control, url: '', host, port, user,
            verify: None, scopes, protocol, type}``: ``host`` and ``port`` the
            protocol's listener, ``user`` the login ``<type>/<label>``. For a
            gRPC type (E4) ``url`` is ``http://<host>:<port>`` of the gRPC
            listener, which ``host`` and ``port`` name too, and ``transport``
            is ``grpc``.

        Raises:
            LabelError: The control id, the node id or a scope name cannot be
                part of a label.
            ValueError: The proxy serves no such type (with the reason, for a
                declared type it cannot serve), or the runtime is not wired
                to the proxy.
            ProxyCoreError: The service is not running.
        """
        # Step 1: a node whose id or scopes cannot be a label's could never
        # use what this returns; refused here, where the control can say so
        scopes = tuple(scopes)
        Label.for_control(control_id, node_id, scopes)
        entry = self._types.get(provider)
        if entry is None:
            refusal = self._types.refusal(provider)
            raise ValueError(refusal or f'The egress proxy knows no {provider!r} credential type')

        # Step 2: a login type (E6): the driver logs in at its protocol's
        # listener as <type>/<label>; the proxy logs in upstream for it
        host, ports = self._reach(runtime)
        protocol = getattr(entry, 'protocol', None)
        if protocol:
            port = ports.get(protocol)
            if port is None:
                raise ValueError(f'The egress proxy has no {protocol} listener for {provider!r} connections')
            label = Label.for_control(control_id, node_id, scopes)
            return {
                'node': node_id,
                'control': control_id,
                'url': '',
                'host': host,
                'port': port,
                'user': f'{provider}/{label}',
                'verify': None,
                'scopes': list(scopes),
                'protocol': protocol,
                'type': provider,
            }

        # Step 3: a gRPC type (E4): its SDK dials the gRPC listener itself,
        # cleartext HTTP/2 on loopback, and names its service in each call
        if entry.transport == 'grpc':
            port = ports.get('grpc')
            if port is None:
                raise ValueError(f'The egress proxy has no gRPC listener for the {provider!r} credential type')
            authority = f'[{host}]:{port}' if ':' in host else f'{host}:{port}'
            return {
                'node': node_id,
                'control': control_id,
                'url': f'http://{authority}',
                'host': host,
                'port': port,
                'user': '',
                'verify': None,
                'scopes': list(scopes),
                'transport': 'grpc',
            }

        # Step 4: where an engine of this runtime reaches the HTTP listener
        port = ports['http']
        authority = f'[{host}]:{port}' if ':' in host else f'{host}:{port}'
        return {
            'node': node_id,
            'control': control_id,
            'url': f'http://{authority}/h/{provider}{entry.client_base}',
            'host': host,
            'port': port,
            'user': '',
            'verify': None,
            'scopes': list(scopes),
        }

    def _reach(self, runtime: str) -> Tuple[str, Dict[str, int]]:
        """
        The address and ports an engine of one runtime reaches the proxy at.

        Args:
            runtime: The engine's runtime.

        Returns:
            ``(host, {listener: port})``.

        Raises:
            ValueError: A runtime other than spawn: docker and k8s are not
                wired to the egress proxy yet.
            ProxyCoreError: The service is not running.
        """
        # Step 1: spawn only, for now
        if runtime in ('docker', 'k8s'):
            raise ValueError(f'The {runtime} runtime is not wired to the egress proxy yet; only spawn is')
        if runtime != 'spawn':
            raise ValueError(f'Unknown engine runtime {runtime!r}')

        # Step 2: a spawned engine connects on loopback, to the address bound
        # or, for a wildcard, to the loopback address of its family
        return self._engine_host, self.ports

    # ==== The proxy's thread ==========================================================

    def _on_proxy_loop(self, fn: Callable[..., None], *args: Any, wait: bool = True) -> None:
        """
        Run a cache change where the cache is read, the proxy's loop: waiting until it is done, or queued.

        The cache is not safe to change from another thread while the loop
        reads it. A caller that needs the change in effect when it returns (a
        revoked engine is refused at once) waits; one for which a change
        queued ahead of everything that follows is enough (:meth:`forget_control`)
        does not.

        Args:
            fn: The change: a cache method, or :meth:`_withdraw`.
            *args: Its arguments.
            wait: Wait for it (bounded by ``_CALL_WAIT``), or queue it and return.

        Raises:
            TimeoutError: Waiting, the loop did not run it within the bound; it
                still runs when the loop gets to it.
        """
        # Step 1: already on the proxy's loop (a callback there): change it at
        # once; waiting on the loop from the loop itself would never return
        core = self._core
        if core is not None:
            try:
                if asyncio.get_running_loop() is core.loop:
                    fn(*args)
                    return
            except RuntimeError:
                pass

        # Step 2: from another thread, under the lifecycle lock so the core
        # cannot stop before the change is queued; with no core, nothing reads the cache
        with self._lifecycle:
            core = self._core
            if core is None:
                fn(*args)
                return

            # Step 3: queued, ahead of anything that reaches the loop after
            # this returns; a failure is logged there, the caller has gone on
            if not wait:
                core.call_soon(_logged, fn, *args)
                return

            async def change() -> None:
                fn(*args)

            pending = asyncio.run_coroutine_threadsafe(change(), core.loop)

        # Step 4: the wait, outside the lock: a worker thread waiting here
        # (forget_row) must not hold the lock that a change queued from the
        # server's loop (forget_control) takes, or that loop stalls behind it
        pending.result(_CALL_WAIT)
