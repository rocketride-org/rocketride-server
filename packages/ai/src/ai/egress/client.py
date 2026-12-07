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
The engine's side of the proxy: what a node's clients are built with (egress proxy plan §5).

Everything here runs inside an engine and works without a round trip:

- :class:`ProxyEndpoints`: where this engine reaches its proxy and the
  engine's per-launch token, read from the ``egress`` section of the task file
  (written by the server at launch; nothing of the proxy is in the engine's
  environment: an engine inherits the server's own ``HTTPS_PROXY``/``HTTP_PROXY``
  through the child-env allowlist, R371, and pointing them at the CONNECT
  listener is E8's step, R77, not built).
- :func:`credential`: a node's proxy URL and label, from its credential's
  resolved value (``{node, control, url, host, port, user, verify, scopes}``,
  computed by the server from its catalog and runtime address and found under
  ``credential`` in the node's config).
- The client hooks (:class:`EgressAuth` for httpx, :class:`EgressRequestsAuth`
  for requests, :func:`sqlalchemy_login_hook` for database drivers):
  they add the label and the engine's token to each request, so neither ever
  sits in a node variable, a log line or a trace. Both headers go to the
  proxy's own origin only: a redirect elsewhere is followed without them.
  Each request also names its binding part (``x-rr-binding``; on the login
  lane the user's last part), read as it is sent: the current binding, or
  ``-`` when none is (:func:`sent_binding`, R396). A client built without
  the hooks names no binding part and is unhooked.
- :func:`shared_ssl_context`: one TLS context per process. A client that builds
  its own loads the CA bundle every time (measured: 808 KB and 5.4 ms per httpx
  client, against 21 KB and 0.16 ms with a shared context).
- :class:`NodeGateway`: all of the above bound to this engine's endpoints. The
  engine's data server builds it from the task file and installs it with
  ``rocketlib.setNodeGateway``, which is what a node's ``self.server`` calls.

The base classes (``ChatBase``, ``StoreGlobalBase``, ``DatabaseGlobalBase``, the
graph base, the Google Workspace and Microsoft 365 bases) call these when they
build their clients in ``beginGlobal`` (plan §5); ``self.server`` exposes
:func:`credential` and :func:`db_url` to node code.
"""

from __future__ import annotations

import ipaddress
import itertools
import os
import socket
import ssl
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, Mapping, Optional, Tuple
from urllib.parse import quote, urljoin

import httpx

from .doors import MAX_FRAME, MAX_HELLO_FRAME, FrameError, decode_message, encode_message, frame_length
from .label import (
    BINDING_HEADER,
    BINDING_SEPARATOR,
    CREDENTIAL_HEADER,
    ENGINE_HEADER,
    NO_BINDING,
    Label,
    LabelError,
    parse_label,
)

#: The engine runtimes (plan §1.5); the token is the password only under spawn.
RUNTIMES = ('spawn', 'docker', 'k8s')

#: The listeners an engine may reach (plan §2).
LISTENERS = (
    'http',
    'doors',
    'connect',
    'grpc',
    'postgres',
    'mysql',
    'mariadb',
    'redis',
    'bolt',
    'mongo',
    'clickhouse',
    'iggy',
)

#: Where a placeholder for the label sits in an account URL whose secret is the URL itself.
LABEL_PLACEHOLDER = '{label}'

#: What a client gets as its own key: the real one is written in by the proxy.
PLACEHOLDER_KEY = 'rr-egress'

#: Connect, read (idle), write and pool-wait limits for clients aimed at the proxy, in seconds.
CLIENT_TIMEOUT = httpx.Timeout(connect=10.0, read=300.0, write=300.0, pool=30.0)

#: The port a URL with none uses, by scheme, so ``http://h`` and ``http://h:80`` are one origin.
_DEFAULT_PORTS = {'http': 80, 'https': 443}


class EgressConfigError(ValueError):
    """The task file's ``egress`` section, or a credential's resolved value, is not usable."""


# ==== The binding (R396) ==========================================================
#
# The proxy uses a label only inside a request of the label's own control: one
# engine may hold several controls, and node code serving one of them must not
# spend another's credential. Every egress request therefore names the binding
# it is made for: the server-minted correlationId of the request current where
# it is made, as the engine's billing sees it (the request tree the work is
# charged to, which self.process carries into threads, pools and loops). Work
# that belongs to no request (a node global being built, a listener's own loop,
# a scan) names the explicit none, NO_BINDING: every hook always names a
# binding part (sent_binding), so the proxy tells a hooked request doing
# engine-level work from an unhooked one, which names no part at all (node
# code that built its client from db_url() or Credential.headers()). The hooks
# read it at each request, never when a client is built: a client built in
# beginGlobal serves every later request of its control.


def _no_binding() -> str:
    """The binding source with none installed: no request is ever current."""
    return ''


_binding_source: Callable[[], str] = _no_binding


def set_binding_source(source: Optional[Callable[[], str]]) -> None:
    """
    Install what names the binding of the work current on the calling thread or task (R396).

    The engine's data server installs it (the binding of the request tree
    current there); with none every hooked request names the explicit none,
    which the proxy serves on the hold alone and counts
    (``task_identity.NONE_REFUSED`` turns it into a refusal on a shared engine).

    Args:
        source: Returns the current binding's ``correlationId``, or ``''``; None removes it.
    """
    global _binding_source
    _binding_source = source if source is not None else _no_binding


def current_binding() -> str:
    """
    The binding of the work current on the calling thread or task: its ``correlationId``, or ``''`` for none (R396).

    Returns:
        The binding; ``''`` when no request is current, no source is
        installed, or the source failed (the proxy then decides as for
        engine-level work, never more).
    """
    try:
        binding = _binding_source()
    except Exception:  # noqa: BLE001 - a hook never fails a request over it: no binding is the strictest answer
        return ''
    return binding if isinstance(binding, str) else ''


def sent_binding() -> str:
    """
    The binding part a hooked request names now: the current binding, or :data:`~ai.egress.label.NO_BINDING` (R396).

    Every hook names one, so a hooked request outside any request (the
    explicit none) is never mistaken for an unhooked one (no part at all).

    Returns:
        The current binding's ``correlationId``, else ``-``.
    """
    return current_binding() or NO_BINDING


def _put_binding(headers: Any) -> None:
    """
    Set a proxy request's ``x-rr-binding`` to the binding part current now: the binding, or the explicit none.

    Always set, replacing any value the caller put there, so a hooked
    request never reaches the proxy with no binding part.

    Args:
        headers: The request's headers (httpx's, httpx2's or requests').
    """
    headers[BINDING_HEADER] = sent_binding()


def login_with_binding(login: str) -> str:
    """
    A login lane user with the current binding part as its last part: ``<type>/<label>/<binding>`` (R396).

    A driver's login carries nothing but its user and password (the
    password is the engine's proof), so the binding rides in the user, read
    as each connection opens.

    Args:
        login: The resolved login user, ``<type>/<label>``.

    Returns:
        The user to log in as: ``<type>/<label>/<binding>`` inside a request,
        ``<type>/<label>/-`` outside one (the explicit none). A login with no
        binding part is an unhooked one (an engine built from ``db_url()``).
    """
    return f'{login}{BINDING_SEPARATOR}{sent_binding()}'


@dataclass(frozen=True)
class ProxyEndpoints:
    """
    Where this engine reaches its proxy, and the proof it presents.

    Attributes:
        runtime: ``spawn``, ``docker`` or ``k8s``.
        host: The proxy's address as this engine reaches it.
        ports: The port of each listener this engine may use.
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


@dataclass(frozen=True)
class Credential:
    """
    What a client is built with: the proxy URL for an account, and the label.

    Attributes:
        url: The URL the client uses in place of the provider's own base URL.
        key: The label (``<control>~<account>~<scopes>``). Not a secret.
        verify: The TLS setting for the hop: the process's shared context.
        token: The engine's per-launch token, added to each request by the hooks.
        connection: The connection the node runs on, by a stable id that is
            no secret (R377): the same across the connection's edits and key
            rotations, another for another connection. A node keys its own
            state by it (a scratch database per connection), never by its
            label (which names the control) or the provider's URL; empty
            when the server named none.
        carry: What the node keys its own state by beside its connection
            (R379): the digest its services file's ``carry`` names, of some
            of the connection's fields and its own config, as the server
            computed it; empty when it declares none. Never logged: kept out
            of the repr.
    """

    url: str
    key: str
    verify: ssl.SSLContext = field(repr=False)
    token: str = field(repr=False)
    connection: str = ''
    carry: str = field(default='', repr=False)

    def headers(self) -> Dict[str, str]:
        """
        The headers the hooks add to each request: the label and the engine's token.

        Hand an SDK a hooked client rather than these as static headers
        (default headers, WebSocket extra headers, gRPC static metadata):
        ``self.server.http`` / ``self.server.async_http``, or the gRPC hooks
        (``grpc_sdk.grpc_channel``, ``grpc_sdk.binding_interceptor``), which
        also name the binding of each request as it is made. A request sent
        with these headers alone is unhooked (it names no binding part; see
        ``task_identity.UNHOOKED_REFUSED``).

        Returns:
            ``{x-rr-credential: label, x-rr-engine: token}``.
        """
        return {CREDENTIAL_HEADER: self.key, ENGINE_HEADER: self.token}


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


def _refuse_http2(kwargs: Mapping[str, Any], factory: str) -> None:
    """
    Refuse an HTTP/2 client on the shared context, whose ALPN list is pinned to HTTP/1.1.

    Such a client would negotiate HTTP/1.1 without saying so, to the proxy and,
    through the CONNECT tunnel, to the destination. No caller asks for one; a
    caller that needs HTTP/2 needs a context of its own.

    Args:
        kwargs: The httpx arguments the factory was given.
        factory: The factory's name, for the error.

    Raises:
        EgressConfigError: ``http2`` is true, or ``http1`` is false.
    """
    if kwargs.get('http2') or kwargs.get('http1', True) is False:
        raise EgressConfigError(
            f'{factory} builds its client on the shared TLS context, whose ALPN list is pinned to HTTP/1.1: '
            'it cannot speak HTTP/2 (http2=True or http1=False); a caller that needs HTTP/2 needs a context of its own'
        )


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


def _label(account_value: Mapping[str, Any], scopes: Iterable[str]) -> Label:
    """
    The label for a credential's resolved value and the scopes asked for: ``<control>~<node>~<scopes>``.

    Raises:
        EgressConfigError: The value lacks its control or node.
    """
    try:
        return Label.for_control(account_value['control'], account_value['node'], tuple(scopes))
    except KeyError as error:
        raise EgressConfigError(f"The credential's resolved value lacks {error}") from None


def credential(endpoints: ProxyEndpoints, account_value: Mapping[str, Any], scopes: Iterable[str] = ()) -> Credential:
    """
    A credential's proxy URL and label, with no round trip.

    Args:
        endpoints: This engine's proxy.
        account_value: The credential's resolved value.
        scopes: The catalog short names of the scopes asked for. None given:
            the names the server resolved for the node (the value's
            ``scopes``), and with none there, everything the approval holds.

    Returns:
        The credential.

    Raises:
        EgressConfigError: The value lacks a field.
        LabelError: A part of the label is not well formed.
    """
    # Step 1: the label from the control, the node and the scopes: those
    # asked for, else the node's own names, which the server resolved from
    # its declaration (a collection's name is never one: it is no label scope)
    asked = tuple(scopes) or tuple(account_value.get('scopes') or ())
    label = _label(account_value, asked)

    # Step 2: the URL the server computed, with the label filled in where the
    # provider's secret is the URL itself
    url = account_value.get('url')
    if not url:
        raise EgressConfigError("The credential's resolved value names no proxy URL")
    connection = account_value.get('connection')
    # What it keys its own state by beside the connection (R379), when it declares a carry
    carry = account_value.get('carry')
    return Credential(
        url=url.replace(LABEL_PLACEHOLDER, str(label)),
        key=str(label),
        verify=shared_ssl_context(endpoints.ca),
        token=endpoints.token,
        connection=connection if isinstance(connection, str) else '',
        carry=carry if isinstance(carry, str) else '',
    )


def _login_for_scopes(login: str, scopes: Tuple[str, ...]) -> str:
    """
    A login type's resolved login (``<type>/<label>``) with the scopes asked for in its label.

    The login lane reads the tier from the label's scopes, so a login asked
    for ``read`` on a value resolved with ``write`` logs in as a read login.

    Args:
        login: The resolved login user, ``<type>/<label>``.
        scopes: The scopes asked for.

    Returns:
        The login, its label's scopes the ones asked for.

    Raises:
        EgressConfigError: The resolved login is not ``<type>/<label>``.
        LabelError: A scope asked for is not well formed.
    """
    name, slash, text = login.partition('/')
    try:
        resolved = parse_label(text)
    except LabelError:
        resolved = None
    if not slash or not name or resolved is None:
        raise EgressConfigError("The credential's resolved value names no <type>/<label> login")
    return f'{name}/{Label(resolved.control, resolved.account, scopes)}'


def db_url(
    endpoints: ProxyEndpoints,
    account_value: Mapping[str, Any],
    database: str,
    scopes: Iterable[str] = (),
    *,
    driver: str = 'postgresql+psycopg2',
) -> str:
    """
    A SQLAlchemy URL to the proxy's listener for a database account, with no password in it.

    Under docker and k8s the proxy completes the login without a password,
    because the connection's address names the engine. Under spawn the
    database base adds the engine's token as the password when each connection
    opens (:func:`sqlalchemy_login_hook`), so no URL a node holds carries one.

    Prefer :func:`db_engine` or :func:`db_connect`, which install the hooks.
    An engine built from the bare URL is unhooked (it names no binding part;
    see ``task_identity.UNHOOKED_REFUSED``).

    Args:
        endpoints: This engine's proxy.
        account_value: The credential's resolved value; its ``host`` and
            ``port`` are the proxy's listener for the account's protocol.
        database: The database to open.
        scopes: The scopes asked for (``read``, ``write``, ``ddl``). For a
            login type they are the scopes of the login's label, so the lane
            grants the tier asked for; none given keeps the resolved login.
        driver: The SQLAlchemy dialect and driver.

    Returns:
        The URL.

    Raises:
        EgressConfigError: The value lacks a field, or a login type's login
            is not ``<type>/<label>``.
    """
    # Step 1: the user name: a login type's value (one naming its protocol)
    # carries the login lane's <type>/<label> (E6; its "/" escaped), its
    # label's scopes the ones asked for when any are; any other value, the
    # label, every character URL-safe
    scopes = tuple(scopes)
    login = account_value.get('user') if account_value.get('protocol') else None
    if isinstance(login, str) and login and scopes:
        login = _login_for_scopes(login, scopes)
    label = quote(login, safe='') if isinstance(login, str) and login else _label(account_value, scopes)
    try:
        host, port = account_value['host'], int(account_value['port'])
    except (KeyError, TypeError, ValueError) as error:
        raise EgressConfigError(f"The credential's resolved value has no usable listener: {error}") from None

    # Step 2: no password, ever
    host = f'[{host}]' if ':' in host else host
    return f'{driver}://{label}@{host}:{port}/{quote(database, safe="")}'


def sqlalchemy_login_hook(endpoints: ProxyEndpoints) -> Callable[..., None]:
    """
    The engine's one ``do_connect`` listener: the binding in the login user, and under spawn the token as password.

    :func:`db_engine` installs it with
    ``sqlalchemy.event.listen(engine, 'do_connect', hook)``, as the engine's
    only ``do_connect`` listener, under every runtime.

    The engine's URL names the login ``<type>/<label>``; the connection logs
    in as ``<type>/<label>/<binding>`` when a request is current where it
    opens, and as ``<type>/<label>/-`` when none is
    (:func:`login_with_binding`, R396), so the proxy uses the label only
    inside a request of its own control and knows the login hooked. A pooled
    connection keeps the binding it logged in under; the login lane's engines
    pool nothing (``NullPool``), so each request opens its own.

    Under spawn the engine's token is the password, so the node never holds
    it; under docker and k8s the proxy knows the engine by its address and no
    password is sent.

    Args:
        endpoints: This engine's proxy.

    Returns:
        The listener.
    """
    token = endpoints.token if endpoints.runtime == 'spawn' else None

    def hook(dialect: Any, conn_rec: Any, cargs: Any, cparams: Dict[str, Any]) -> None:
        user = cparams.get('user')
        if isinstance(user, str) and user:
            cparams['user'] = login_with_binding(user)
        if token is not None:
            cparams['password'] = token

    return hook


#: The SQLAlchemy dialect and driver for each protocol the login lane serves (egress proxy E6a). Keyed by the
#: protocol, the wire the proxy's listener speaks, which the dialect must match: the ``mariadb`` listener greets
#: as MariaDB, and SQLAlchemy's ``mariadb`` dialect refuses a server that is not.
LOGIN_DRIVERS = {'postgres': 'postgresql+psycopg2', 'mysql': 'mysql+pymysql', 'mariadb': 'mariadb+pymysql'}

#: What a raw driver's ``connect`` is told by the login lane itself, never by the caller: where the listener is,
#: who logs in, and the password (the engine's token under spawn). ``passwd`` is PyMySQL's old name for it;
#: libpq's ``hostaddr`` (an address used instead of the host's), ``dsn`` and ``service`` (a pg_service.conf
#: entry) could each send the token somewhere else, and ``unix_socket`` (PyMySQL) another way in
_LOGIN_KEYS = frozenset(
    {
        'host',
        'port',
        'user',
        'password',
        'passwd',
        'hostaddr',
        'dsn',
        'service',
        'unix_socket',
        # PyMySQL reads an option file only when told to, and one could name a unix_socket that wins over host
        'read_default_file',
        'read_default_group',
    }
)


def _login_protocol(account_value: Mapping[str, Any], protocol: Optional[str] = None) -> str:
    """
    The protocol a database login's resolved value names, which the login lane serves.

    Args:
        account_value: The credential's resolved value.
        protocol: The protocol the caller builds for, or None for the value's own.

    Returns:
        ``postgres``, ``mysql`` or ``mariadb``.

    Raises:
        EgressConfigError: The value is no database login, or one of another protocol than ``protocol``.
    """
    own = account_value.get('protocol')
    if own not in LOGIN_DRIVERS:
        raise EgressConfigError("The credential's resolved value is no database login the proxy serves")
    if protocol is not None and protocol != own:
        raise EgressConfigError(f"The credential's resolved value is a {own} login, not a {protocol} one")
    return own


def db_params(
    endpoints: ProxyEndpoints,
    account_value: Mapping[str, Any],
    database: str,
    *,
    protocol: Optional[str] = None,
) -> Dict[str, Any]:
    """
    A raw driver's ``connect`` arguments for the proxy's login lane, with no password among them.

    The listener and the login user (``<type>/<label>``) are the ones the
    server resolved into the value. The hop to the proxy is loopback, so a
    PostgreSQL client is told not to ask for TLS (``sslmode='disable'``); the
    proxy's MySQL listeners never offer it. Under spawn the password is the
    engine's token, which :func:`db_connect` and :func:`db_engine` add when
    the connection opens, so nothing a node holds carries it.

    Args:
        endpoints: This engine's proxy.
        account_value: The credential's resolved value for a login type:
            ``host`` and ``port`` are the protocol's listener, ``user`` the login.
        database: The database to open: the node's own field, which the
            connection must allow.
        protocol: The protocol the arguments are for; None for the value's own.

    Returns:
        ``{host, port, user, dbname, sslmode}`` for PostgreSQL (libpq's
        names), ``{host, port, user, database}`` for MySQL and MariaDB.

    Raises:
        EgressConfigError: The value is no database login of that protocol,
            lacks a usable listener or login, or the hop is TLS (k8s), which
            the proxy's database listeners do not speak.
    """
    # Step 1: a login of a protocol the lane serves, on a plain hop
    protocol = _login_protocol(account_value, protocol)
    if endpoints.ca:
        raise EgressConfigError("The proxy's database listeners are not reachable over the TLS hop of k8s")

    # Step 2: the listener and the login the server resolved, checked
    try:
        host, port, user = account_value['host'], int(account_value['port']), account_value['user']
    except (KeyError, TypeError, ValueError) as error:
        raise EgressConfigError(f"The credential's resolved value has no usable listener: {error}") from None
    if not isinstance(host, str) or not host or not isinstance(user, str) or not user:
        raise EgressConfigError("The credential's resolved value names no listener host or login user")

    # Step 3: the database under each driver's own name for it; no password, ever.
    # For libpq, every parameter the engine's environment could otherwise set
    # to change where it connects or how it logs in is given here, since an
    # explicit one wins: PGHOSTADDR (hostaddr, the listener's own address),
    # PGSSLMODE and PGGSSENCMODE (the hop is plain loopback), PGOPTIONS
    # (startup options, none), PGPASSFILE (no password file is read; under
    # spawn the token is the password)
    if protocol == 'postgres':
        params = {'host': host, 'port': port, 'user': user, 'dbname': database}
        # The listener's address itself, so PGHOSTADDR cannot send the login
        # elsewhere: an IP as given, and `localhost` (the name a loopback bind
        # hands engines) as the loopback address the proxy listens on
        if _is_ip(host):
            params['hostaddr'] = host
        elif host == 'localhost':
            params['hostaddr'] = '127.0.0.1'
        params.update(sslmode='disable', gssencmode='disable', options='', passfile=os.devnull)
        return params
    return {'host': host, 'port': port, 'user': user, 'database': database}


def _is_ip(host: str) -> bool:
    """True when a host is an IP address (libpq's hostaddr takes one), not a name."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def db_engine(
    endpoints: ProxyEndpoints,
    account_value: Mapping[str, Any],
    database: str,
    *,
    driver: Optional[str] = None,
    **create_engine_kwargs: Any,
) -> Any:
    """
    A SQLAlchemy engine on the proxy's login lane, whose URL carries no password.

    The URL is built from :func:`db_params`, so it names the login the
    server resolved (``<type>/<label>``, escaped where the URL needs it).
    :func:`sqlalchemy_login_hook` is installed as the engine's one
    ``do_connect`` listener: as each connection opens it puts the current
    binding into the login user (R396) and, under spawn, the engine's token in
    as the password, so the node never holds it; under docker the proxy knows
    the engine by its address and no password is sent.

    Args:
        endpoints: This engine's proxy.
        account_value: The credential's resolved value for a login type.
        database: The database to open.
        driver: The SQLAlchemy dialect and driver; None picks the protocol's
            (:data:`LOGIN_DRIVERS`).
        **create_engine_kwargs: Further ``sqlalchemy.create_engine``
            arguments (``poolclass``, ``connect_args`` ...).

    Returns:
        The engine.

    Raises:
        EgressConfigError: The value is no usable database login, or
            ``connect_args`` names an argument the lane sets itself (the
            listener, the login, the database or the password).
    """
    # Imported here: the server's own process imports this module, and only an engine's database nodes build engines
    from sqlalchemy import create_engine, event
    from sqlalchemy.engine import URL

    # Step 1: the login lane's arguments, and the dialect the listener's greeting fits
    protocol = _login_protocol(account_value)
    params = db_params(endpoints, account_value, database, protocol=protocol)

    # SQLAlchemy merges connect_args over the URL's own parameters, so none may
    # name what the lane sets itself, as with db_connect's arguments
    clash = sorted(set(create_engine_kwargs.get('connect_args') or ()) & (set(params) | _LOGIN_KEYS))
    if clash:
        raise EgressConfigError(f'The login lane sets {", ".join(clash)} itself')

    # Every libpq parameter db_params pins (sslmode, hostaddr, gssencmode, options, passfile) rides the URL's query
    query = {
        name: str(value) for name, value in params.items() if name not in ('host', 'port', 'user', 'dbname', 'database')
    }
    url = URL.create(
        driver or LOGIN_DRIVERS[protocol],
        username=params['user'],
        host=params['host'],
        port=params['port'],
        database=database,
        query=query,
    )

    # Step 2: the engine and its one do_connect listener, which puts the current
    # binding into the login user (R396) and under spawn the token in, as each connection opens
    engine = create_engine(url, **create_engine_kwargs)
    event.listen(engine, 'do_connect', sqlalchemy_login_hook(endpoints))
    return engine


def db_connect(
    endpoints: ProxyEndpoints,
    account_value: Mapping[str, Any],
    connect: Callable[..., Any],
    database: str,
    **kwargs: Any,
) -> Any:
    """
    Open a raw driver connection on the proxy's login lane (``psycopg2.connect``, ``pymysql.connect``).

    The driver gets :func:`db_params` and, under spawn, the engine's token as
    the password, passed straight into ``connect`` and kept in no variable
    the caller can read.

    Args:
        endpoints: This engine's proxy.
        account_value: The credential's resolved value for a login type.
        connect: The driver's connect function.
        database: The database to open.
        **kwargs: Further ``connect`` arguments (``connect_timeout`` ...).

    Returns:
        What ``connect`` returns: the driver's connection.

    Raises:
        EgressConfigError: The value is no usable database login, or
            ``kwargs`` names an argument the lane sets itself (the listener,
            the login, the database or the password).
    """
    # Step 1: the lane's own arguments, which no caller overrides; the login
    # user names the binding current as the connection opens (R396)
    params = db_params(endpoints, account_value, database)
    clash = sorted(set(kwargs) & (set(params) | _LOGIN_KEYS))
    if clash:
        raise EgressConfigError(f'The login lane sets {", ".join(clash)} itself')
    params['user'] = login_with_binding(params['user'])

    # Step 2: under spawn the token is the password; under docker the proxy knows the engine by its address
    if endpoints.runtime == 'spawn':
        return connect(**params, **kwargs, password=endpoints.token)
    return connect(**params, **kwargs)


def _origin(url: Any) -> Optional[Tuple[str, str, int]]:
    """
    A URL's origin: its scheme, host and port, the port filled in from the scheme.

    Args:
        url: An absolute URL, as text or an ``httpx.URL``.

    Returns:
        The origin, or None when the URL does not parse (never the proxy's).
    """
    try:
        parsed = url if isinstance(url, httpx.URL) else httpx.URL(str(url))
    except (httpx.InvalidURL, TypeError, ValueError):
        return None
    return parsed.scheme, parsed.host, parsed.port or _DEFAULT_PORTS.get(parsed.scheme, 0)


class EgressAuth(httpx.Auth):
    """
    An httpx hook that adds the label and the engine's token to each request for the proxy, and to nothing else.

    httpx runs an auth flow once per ``send`` and follows redirects inside it,
    copying the first request's headers onto every hop, so a redirect off the
    proxy would carry the engine's token with it. :meth:`on_request` is an
    ``event_hooks['request']`` hook, which httpx runs for every hop, and strips
    both headers from any request whose origin is not the proxy's.
    :func:`http_client` and :func:`async_http_client` install it; a client
    built elsewhere that follows redirects must install it too.
    """

    def __init__(self, credential_: Credential) -> None:
        """
        Args:
            credential_: The account's credential.
        """
        self._headers = credential_.headers()
        self._proxy = _origin(credential_.url)

    def _for_proxy(self, url: Any) -> bool:
        """Whether a request to this URL goes to the proxy's own origin."""
        origin = _origin(url)
        return origin is not None and origin == self._proxy

    def auth_flow(self, request: httpx.Request):
        """Add the two headers, and the binding current now (R396), when the request is for the proxy, then send."""
        if self._for_proxy(request.url):
            request.headers.update(self._headers)
            _put_binding(request.headers)
        yield request

    def on_request(self, request: httpx.Request) -> None:
        """
        Strip both headers and the binding from a request off the proxy's origin, redirect hops included.

        Only ever strips: a chain that has left the proxy does not get them
        back if it is sent back there, so another origin cannot steer the
        engine's credentials to a proxy path of its choosing.

        Args:
            request: The request about to be sent.
        """
        if not self._for_proxy(request.url):
            for name in (*self._headers, BINDING_HEADER):
                request.headers.pop(name, None)

    async def on_request_async(self, request: httpx.Request) -> None:
        """
        :meth:`on_request` for an ``httpx.AsyncClient``, which awaits its hooks.

        Args:
            request: The request about to be sent.
        """
        self.on_request(request)


class EgressRequestsAuth:
    """
    A requests hook (``session.auth = …``) that adds the label and the engine's token to each request for the proxy.

    requests applies an auth once, then builds each redirect hop by copying the
    request just answered (``Session.resolve_redirects``) with its headers. The
    response hook this registers runs before that copy, and strips both headers
    when the redirect leaves the proxy's origin, so neither reaches that hop or
    any after it.
    """

    def __init__(self, credential_: Credential) -> None:
        """
        Args:
            credential_: The account's credential.
        """
        self._headers = credential_.headers()
        self._proxy = _origin(credential_.url)

    def _for_proxy(self, url: Any) -> bool:
        """Whether a request to this URL goes to the proxy's own origin."""
        origin = _origin(url)
        return origin is not None and origin == self._proxy

    def __call__(self, request: Any) -> Any:
        """
        Add the two headers to a prepared request for the proxy, and watch where it is redirected.

        Args:
            request: The prepared request.

        Returns:
            The same request.
        """
        if self._for_proxy(request.url):
            request.headers.update(self._headers)
            _put_binding(request.headers)
        request.register_hook('response', self._on_response)
        return request

    def _on_response(self, response: Any, **kwargs: Any) -> Any:
        """
        Before a redirect is followed, strip both headers from the request it is copied from when it leaves the proxy.

        Args:
            response: The response just received.
            **kwargs: What requests passes every hook (timeout, verify …).

        Returns:
            The same response.
        """
        if response.is_redirect and not self._for_proxy(urljoin(response.url, response.headers['location'])):
            for name in (*self._headers, BINDING_HEADER):
                response.request.headers.pop(name, None)
        return response


#: The header the egress proxy marks its own refusals with (``http_relay.refusal``): never on a provider's answer.
REFUSED_HEADER = 'x-rr-proxy'

#: The header a refusal carries its ``<code>: <sentence>`` in as well (``http_relay.REFUSAL_HEADER``), for an
#: answer with no body: a HEAD's, an SDK's stat.
REFUSAL_REASON_HEADER = 'x-rr-proxy-error'

#: The longest refusal reason a node quotes.
_REASON_MAX = 500


def _folded(text: Any) -> Optional[str]:
    """``text`` on one line and bounded, or None when it is no text or empty."""
    if not isinstance(text, str) or not text.strip():
        return None
    text = ' '.join(text.split())
    return text if len(text) <= _REASON_MAX else text[: _REASON_MAX - 1] + '…'


def proxy_refusal(response: Any) -> Optional[str]:
    """
    The egress proxy's own reason, when it (not the provider) refused a request; None otherwise.

    The proxy answers a request it will not send with ``{"error": code,
    "message": sentence}``, the header ``x-rr-proxy: refused``, and the same
    code and sentence in ``x-rr-proxy-error: <code>: <sentence>`` for an
    answer with no body (a HEAD's). The sentence names the connection's type
    and what was refused, never a key, a label or a value, so a node may
    show it to a person or an agent (R344: the converted nodes showed
    ``HTTP 403`` and nothing more, or the proxy's own address).

    Args:
        response: An ``httpx.Response`` (its body read), or anything without
            headers (then None).

    Returns:
        The body's sentence; else the header's sentence (a HEAD's answer);
        else the body's code; else a sentence naming the status. None when
        the response is not the proxy's refusal.
    """
    headers = getattr(response, 'headers', None)
    if headers is None or headers.get(REFUSED_HEADER) != 'refused':
        return None
    status = getattr(response, 'status_code', 0)
    try:
        body = response.json()
    except Exception:  # noqa: BLE001 - no body, or one that is not JSON: the header and the status say enough
        body = None
    body = body if isinstance(body, dict) else {}

    # Step 1: the body's sentence
    message = _folded(body.get('message'))
    if message:
        return message

    # Step 2: the header's "<code>: <sentence>" (an answer with no body): its sentence, else its code
    reason = headers.get(REFUSAL_REASON_HEADER)
    if isinstance(reason, str) and reason.strip():
        code, separator, sentence = reason.partition(': ')
        header_reason = _folded(sentence) if separator else None
        if header_reason or _folded(code):
            return header_reason or _folded(code)

    # Step 3: the body's code, else the status
    return _folded(body.get('error')) or f'the egress proxy refused the request (HTTP {status})'


#: The header a destination refusal carries its stable code in (``http_relay.REFUSAL_REASON_CODE_HEADER``).
REFUSAL_REASON_CODE_HEADER = 'x-rr-proxy-reason'


def proxy_refusal_reason(response: Any) -> Optional[str]:
    """
    The stable code of the egress proxy's destination refusal (R493), or None.

    A node that tells refusals apart (a plain-http key, a private address,
    a name that does not resolve) branches on this code, never on the
    sentence :func:`proxy_refusal` returns, whose words may change. The codes
    are ``ai.egress.destination.REFUSAL_REASONS``.

    Args:
        response: An ``httpx.Response`` (its body read), or anything without headers (then None).

    Returns:
        The body's ``reason``, else the header's; None when the response is
        not the proxy's refusal or carries no code (a refusal other than a
        destination's).
    """
    headers = getattr(response, 'headers', None)
    if headers is None or headers.get(REFUSED_HEADER) != 'refused':
        return None
    try:
        body = response.json()
    except Exception:  # noqa: BLE001 - no body, or one that is not JSON: the header says it
        body = None
    reason = body.get('reason') if isinstance(body, dict) else None
    if not isinstance(reason, str) or not reason:
        reason = headers.get(REFUSAL_REASON_CODE_HEADER)
    return reason if isinstance(reason, str) and reason else None


#: The proxy's codes for a request that had begun to go out when the provider failed it (a read
#: or write timeout, a connection broken mid-request): the provider may have acted on it, so a
#: write's outcome is unknown. Every other code is for a request that never left the proxy.
SENT_ERROR_CODES = frozenset({'upstream_slow', 'upstream_broken'})


def proxy_error_code(response: Any) -> Optional[str]:
    """
    The egress proxy's error code for a request it answered itself (``upstream_broken``, ``request_not_allowed``), or None.

    A node that must tell a request that never left the proxy from one the
    provider may have acted on (:data:`SENT_ERROR_CODES`) branches on this
    code, never on the sentence :func:`proxy_refusal` returns.

    Args:
        response: An ``httpx.Response`` or ``requests.Response`` (its body read), or anything without headers (then None).

    Returns:
        The body's ``error``, else the code of the ``x-rr-proxy-error`` header (an answer with no body); None when the
        response is not the proxy's own answer or carries no code.
    """
    headers = getattr(response, 'headers', None)
    if headers is None or headers.get(REFUSED_HEADER) != 'refused':
        return None
    try:
        body = response.json()
    except Exception:  # noqa: BLE001 - no body, or one that is not JSON: the header says it
        body = None
    code = body.get('error') if isinstance(body, dict) else None
    if not isinstance(code, str) or not code:
        header = headers.get(REFUSAL_REASON_HEADER)
        code = header.partition(': ')[0] if isinstance(header, str) else None
    return code.strip() if isinstance(code, str) and code.strip() else None


def http_client(credential_: Credential, **kwargs: Any) -> httpx.Client:
    """
    An httpx client aimed at the proxy for one account.

    ``trust_env`` is off: a request already addressed to the proxy must not
    be tunnelled through whatever the engine's ``HTTPS_PROXY`` names (the
    server's own proxy, inherited, today; the CONNECT listener once E8, R77,
    points it there).

    Args:
        credential_: The account's credential.
        **kwargs: Further ``httpx.Client`` arguments. Request hooks in
            ``event_hooks`` run before the one that strips the proxy's headers
            off other origins.

    Returns:
        The client.
    """
    if isinstance(credential_.verify, _PinnedAlpnContext):
        _refuse_http2(kwargs, 'http_client')
    auth = EgressAuth(credential_)
    hooks = dict(kwargs.pop('event_hooks', None) or {})
    hooks['request'] = [*hooks.get('request', ()), auth.on_request]
    kwargs.setdefault('timeout', CLIENT_TIMEOUT)
    return httpx.Client(
        base_url=credential_.url,
        auth=auth,
        event_hooks=hooks,
        verify=credential_.verify,
        trust_env=False,
        **kwargs,
    )


def async_http_client(credential_: Credential, **kwargs: Any) -> httpx.AsyncClient:
    """
    The asyncio form of :func:`http_client`.

    Args:
        credential_: The account's credential.
        **kwargs: Further ``httpx.AsyncClient`` arguments, ``event_hooks`` as
            for :func:`http_client`.

    Returns:
        The client.
    """
    if isinstance(credential_.verify, _PinnedAlpnContext):
        _refuse_http2(kwargs, 'async_http_client')
    auth = EgressAuth(credential_)
    hooks = dict(kwargs.pop('event_hooks', None) or {})
    hooks['request'] = [*hooks.get('request', ()), auth.on_request_async]
    kwargs.setdefault('timeout', CLIENT_TIMEOUT)
    return httpx.AsyncClient(
        base_url=credential_.url,
        auth=auth,
        event_hooks=hooks,
        verify=credential_.verify,
        trust_env=False,
        **kwargs,
    )


def open_egress_client(endpoints: ProxyEndpoints, label: Optional[Label] = None, **kwargs: Any) -> httpx.Client:
    """
    An httpx client for open egress: every request goes through the CONNECT listener, with no key.

    Args:
        endpoints: This engine's proxy.
        label: The control's label, so the org's policy applies; None reaches
            only the platform hosts.
        **kwargs: Further ``httpx.Client`` arguments.

    Returns:
        The client.
    """
    _refuse_http2(kwargs, 'open_egress_client')
    # The CONNECT listener; TLS to the destination with the shared context
    kwargs.setdefault('timeout', CLIENT_TIMEOUT)
    return httpx.Client(
        proxy=_open_egress_proxy(endpoints, label), verify=shared_ssl_context(), trust_env=False, **kwargs
    )


def async_open_egress_client(
    endpoints: ProxyEndpoints, label: Optional[Label] = None, **kwargs: Any
) -> httpx.AsyncClient:
    """
    The asyncio form of :func:`open_egress_client`.

    Args:
        endpoints: This engine's proxy.
        label: The control's label, so the org's policy applies; None reaches
            only the platform hosts.
        **kwargs: Further ``httpx.AsyncClient`` arguments.

    Returns:
        The client.
    """
    _refuse_http2(kwargs, 'async_open_egress_client')
    kwargs.setdefault('timeout', CLIENT_TIMEOUT)
    return httpx.AsyncClient(
        proxy=_open_egress_proxy(endpoints, label), verify=shared_ssl_context(), trust_env=False, **kwargs
    )


def _open_egress_proxy(endpoints: ProxyEndpoints, label: Optional[Label]) -> httpx.Proxy:
    """
    The CONNECT listener as an httpx proxy, carrying the proxy's own headers.

    One place builds them for the sync and the asyncio client, so the two
    cannot drift on what the engine presents to its proxy.

    A labelled client names the binding part current when it is built
    (R396): httpx sends a proxy's headers as they were given, so a client
    made for one call (``with self.server.http() as client``) names that
    call's request, and one built outside any request names the explicit
    none. One kept past its request names an ended binding: on a shared
    engine, or one more than one control holds, the proxy refuses it 403
    ``not_bound`` (an ended binding is no live request of the label's
    control); only on a private engine one control holds is it read as that
    control's engine-level work. Build such a client per call.

    Args:
        endpoints: This engine's proxy.
        label: The control's label, or None.

    Returns:
        The proxy.
    """
    # The engine's proof, the label and its binding ride the CONNECT (or the
    # forwarded plain-HTTP request's proxy headers), never the tunnel to the destination
    headers = {ENGINE_HEADER: endpoints.token}
    if label is not None:
        headers['proxy-authorization'] = f'Bearer {label}'
        headers[BINDING_HEADER] = sent_binding()
    return httpx.Proxy(f'http://{endpoints.address("connect")}', headers=headers)


def _account_value(account: Any) -> Mapping[str, Any]:
    """
    Check that a node passed a credential's resolved value, not a bare name.

    Args:
        account: What the node passed.

    Returns:
        The value.

    Raises:
        EgressConfigError: It is not a mapping. The message names its type
            only, so nothing the node holds lands in a log through it.
    """
    if not isinstance(account, Mapping):
        raise EgressConfigError(
            f"Pass the credential's resolved value as the node's config holds it, not a {type(account).__name__}"
        )
    return account


#: Seconds a door connection has to connect and say hello.
DOOR_CONNECT_TIMEOUT = 10.0

#: Seconds a door request waits for its reply: past a statement's longest
#: timeout (300 s), a provisioner call and a wait for the proxy's worker pool.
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
    This engine process's one connection to the proxy's doors listener, made on first use and again after a drop.

    Thread-safe: nodes call from worker threads. Each request carries its own
    ``seq``; one connection serves every thread at once.
    """

    def __init__(self, endpoints: ProxyEndpoints) -> None:
        """
        Args:
            endpoints: This engine's proxy, from the task file.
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

            # Step 2: the listener's address; an engine without one has no doors
            endpoints = self._endpoints
            port = endpoints.ports.get('doors')
            if port is None:
                raise _door_error("this engine has no doors: the server's egress proxy names no doors listener")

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
    This engine's way out through its proxy: what a node's ``self.server`` calls (plan §5).

    Built once per engine process by the data server from the task file's
    ``egress`` section, and installed with ``rocketlib.setNodeGateway``;
    rocketlib never imports this package and only calls the four methods
    below. Nothing here makes a round trip: each method builds from the
    endpoints and the credential's resolved value
    (``{node, control, url, host, port, user, verify, scopes}``, computed by
    the server). The engine's token stays inside this object, the
    :class:`Credential` (hidden from its repr) and the client hooks.

    Every client shares the process's TLS context (:func:`shared_ssl_context`).
    """

    __slots__ = ('_endpoints', '_doors', '_doors_lock')

    def __init__(self, endpoints: ProxyEndpoints) -> None:
        """
        Args:
            endpoints: This engine's proxy, from the task file.
        """
        self._endpoints = endpoints
        self._doors: Optional[_DoorsLink] = None
        self._doors_lock = threading.Lock()

    def door_request(
        self, command: str, arguments: Mapping[str, Any], data: Optional[bytes] = None
    ) -> Tuple[Dict[str, Any], Optional[bytes]]:
        """
        One door operation over the proxy's doors listener (R7 §7.2): what a node's database, vector and graph doors send.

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
            DoorError: No doors listener for this engine, or the transport failed.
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
            (the proxy is off, or this runtime is not wired to it yet).

        Raises:
            EgressConfigError: The section is there and not usable.
        """
        # Step 1: no section, no proxy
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

    def proxy_origins(self) -> frozenset:
        """
        Every origin of this engine's proxy: ``(scheme, host, port)`` for each listener, as :func:`_origin` reads a URL.

        What an engine-wide hook (``aws_sdk.install_botocore_binding_hook``)
        compares a request's URL with, so it names the binding to the proxy
        and to nothing else. Holds no token.

        Returns:
            The origins.
        """
        endpoints = self._endpoints
        found = (_origin(f'{endpoints.scheme}://{endpoints.address(name)}/') for name in endpoints.ports)
        return frozenset(origin for origin in found if origin is not None)

    def credential(self, account: Mapping[str, Any], scopes: Iterable[str] = ()) -> Credential:
        """
        An account's proxy URL and label, for a client the node builds itself.

        Example, in ``beginGlobal``::

            cred = self.server.credential(self.config.account, ['chat'])
            self.client = OpenAI(
                base_url=cred.url,
                api_key='rr-egress',  # a placeholder: the proxy writes the real key in
                http_client=self.server.http(self.config.account, ['chat']),
            )

        Args:
            account: The credential's resolved value.
            scopes: The catalog short names of the scopes asked for; none asks
                for everything the approval holds.

        Returns:
            The credential: ``url``, ``key`` (the label), ``verify``.

        Raises:
            EgressConfigError: The value is not one, or lacks a field.
            LabelError: A part of the label is not well formed.
        """
        return credential(self._endpoints, _account_value(account), scopes)

    def db_url(
        self,
        account: Mapping[str, Any],
        database: str,
        scopes: Iterable[str] = (),
        *,
        driver: str = 'postgresql+psycopg2',
    ) -> str:
        """
        A SQLAlchemy URL to the proxy's database listener, with the label as its user and no password.

        Prefer the hooked forms, which name the binding of each connection as it opens::

            engine = self.server.db_engine('sales', poolclass=NullPool)
            conn = self.server.db_connect(psycopg2.connect, 'sales')

        An engine built from the bare URL is unhooked (it names no binding
        part; see ``task_identity.UNHOOKED_REFUSED``).

        Args:
            account: The credential's resolved value.
            database: The database to open.
            scopes: The scopes asked for (``read``, ``write``, ``ddl``).
            driver: The SQLAlchemy dialect and driver.

        Returns:
            The URL.

        Raises:
            EgressConfigError: The value is not one, or lacks a field.
            LabelError: A part of the label is not well formed.
        """
        return db_url(self._endpoints, _account_value(account), database, scopes, driver=driver)

    def db_engine(
        self,
        account: Mapping[str, Any],
        database: str,
        *,
        driver: Optional[str] = None,
        **create_engine_kwargs: Any,
    ) -> Any:
        """
        A SQLAlchemy engine on the proxy's login lane: no password in its URL, the token added as each connection opens.

        Example, in ``beginGlobal``::

            self.engine = self.server.db_engine('sales', poolclass=NullPool)

        Args:
            account: The credential's resolved value for a login type.
            database: The database to open.
            driver: The SQLAlchemy dialect and driver; None picks the protocol's.
            **create_engine_kwargs: Further ``sqlalchemy.create_engine`` arguments.

        Returns:
            The engine.

        Raises:
            EgressConfigError: The value is not one, or no usable database login.
        """
        return db_engine(self._endpoints, _account_value(account), database, driver=driver, **create_engine_kwargs)

    def db_connect(self, account: Mapping[str, Any], connect: Callable[..., Any], database: str, **kwargs: Any) -> Any:
        """
        A raw driver connection on the proxy's login lane, the token passed as the password under spawn.

        Example::

            conn = self.server.db_connect(psycopg2.connect, 'sales', connect_timeout=3)

        Args:
            account: The credential's resolved value for a login type.
            connect: The driver's connect function (``psycopg2.connect``, ``pymysql.connect``).
            database: The database to open.
            **kwargs: Further ``connect`` arguments.

        Returns:
            The driver's connection.

        Raises:
            EgressConfigError: The value is not one, no usable database login,
                or ``kwargs`` names an argument the lane sets itself.
        """
        return db_connect(self._endpoints, _account_value(account), connect, database, **kwargs)

    def http(
        self, account: Optional[Mapping[str, Any]] = None, scopes: Iterable[str] = (), **kwargs: Any
    ) -> httpx.Client:
        """
        An httpx client aimed at the proxy: for one account, or open egress with none.

        With an account, the client's base URL is the account's proxy URL and
        its hook adds the label and the engine's token to each request. With
        none, every request goes through the CONNECT listener with no label,
        which reaches only the platform hosts (PyPI, the Hugging Face hub).

        Example::

            with self.server.http(self.config.account) as client:
                rows = client.get('/v1/items').json()

        Args:
            account: The credential's resolved value, or None for open egress.
            scopes: The scopes asked for; ignored for open egress.
            **kwargs: Further ``httpx.Client`` arguments.

        Returns:
            The client; the caller closes it.

        Raises:
            EgressConfigError: The value is not one, or lacks a field; or this
                engine reaches no CONNECT listener.
            LabelError: A part of the label is not well formed.
        """
        if account is None:
            return open_egress_client(self._endpoints, **kwargs)
        return http_client(self.credential(account, scopes), **kwargs)

    def async_http(
        self, account: Optional[Mapping[str, Any]] = None, scopes: Iterable[str] = (), **kwargs: Any
    ) -> httpx.AsyncClient:
        """
        The asyncio form of :meth:`http`.

        Example::

            async with self.server.async_http(self.config.account) as client:
                rows = (await client.get('/v1/items')).json()

        Args:
            account: The credential's resolved value, or None for open egress.
            scopes: The scopes asked for; ignored for open egress.
            **kwargs: Further ``httpx.AsyncClient`` arguments.

        Returns:
            The client; the caller closes it.

        Raises:
            EgressConfigError: The value is not one, or lacks a field; or this
                engine reaches no CONNECT listener.
            LabelError: A part of the label is not well formed.
        """
        if account is None:
            return async_open_egress_client(self._endpoints, **kwargs)
        return async_http_client(self.credential(account, scopes), **kwargs)
