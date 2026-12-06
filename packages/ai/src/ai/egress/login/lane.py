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
What every login-lane protocol shares: the login's checks, the upstream it names, TLS, and open sessions.

A terminator (:mod:`.postgres`, :mod:`.mysql`) speaks its protocol on both
sides; this module answers its questions, in order:

1. Which engine is this? :meth:`LoginLane.engine_by_token` (Postgres: the
   driver sends the per-launch token as a cleartext password over loopback)
   or :meth:`LoginLane.engine_by_check` (MySQL: a ``caching_sha2_password``
   scramble, checked against each engine's stored SHA-256 of its token).
2. What may it log in to? :meth:`LoginLane.authorize` splits the login user
   ``<type>/<label>``, asks identity for the label's grant, checks the
   database the driver named against the connection's allowed targets, picks
   the tier (``write``: the connection's user; only ``read``: its read-only
   user, never the write user), resolves the host once through the
   destination check and fixes the TLS policy.
3. Open it: :meth:`LoginLane.open` connects to the first reachable checked
   address. The terminator then does TLS and the upstream login itself,
   within :meth:`LoginLane.host_bound` per host (libpq's per-host
   connect_timeout), and refuses a database that answers without TLS when
   the connection has a client certificate, whatever its sslmode.
4. Track it: :meth:`LoginLane.track` registers the two sockets of a session,
   which :meth:`LoginLane.close_engine` (an engine's token revoked),
   :meth:`LoginLane.close_control` (a control's hold ended or its accounts
   changed) and :meth:`LoginLane.close_row` (its keyring row deleted or
   changed) cut.

Nothing here logs or raises a password or a token: a :class:`LoginRefused`
carries a stable code and a message safe to show the node.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
import ipaddress
import logging
import os
import re
import socket
import ssl
import tempfile
import dataclasses
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple
from urllib.parse import urlsplit

from ..credential_types import CredentialType, CredentialTypes, FieldMissing
from ..destination import DestinationRefused, IPAddress, NameUnresolved, resolve_destination
from ..identity import EngineRef, Grant, Identity, IdentityError
from ..label import BINDING_SEPARATOR, LabelError, parse_binding, parse_label
from ..trust import OperatorRoots, verified_context

# =============================================================================
# CONSTANTS
# =============================================================================

#: The protocols this proxy has a terminator for; the engine's grammar names more
SERVED_PROTOCOLS = ('postgres', 'mysql', 'mariadb')

#: libpq's sslmode values, the credential's ``sslmode`` field (default ``prefer``)
SSLMODES = ('disable', 'allow', 'prefer', 'require', 'verify-ca', 'verify-full')

#: The modes that refuse an upstream which cannot do TLS
_NEEDS_TLS = ('require', 'verify-ca', 'verify-full')

#: What a login is told when the database answers without TLS and the connection's sslmode needs it
NO_TLS = 'The database does not offer TLS, which the connection requires'

#: What a login is told when the database answers without TLS and only the client certificate needs it
#: (sslmode prefer): the certificate is presented on TLS only, and the password never goes in plaintext instead
NO_TLS_FOR_CLIENT_CERT = 'The connection has a client certificate, so the server must use TLS; it answered without TLS'

#: The tier names a login type's scopes take
READ_SCOPE = 'read'
WRITE_SCOPE = 'write'

#: The tiers, which share a login connection's scopes list with the databases it allows (D1)
LOGIN_TIERS = (READ_SCOPE, WRITE_SCOPE)

#: Why no database named as a tier is granted: it would grant that tier too
LOGIN_TIER_REFUSAL = (
    "read and write are the tier names; a database with that name can't be granted through a login connection"
)

#: Seconds to reach one upstream address before trying the next
CONNECT_TIMEOUT = 10.0

#: Logins not yet proven to come from an engine, across every listener. Past
#: this the OLDEST such connection is cut to admit a new one (never a refusal,
#: and never a proven login): idle sockets cannot lock anyone out, and the file
#: descriptors held stay bounded. RESIDUAL: a local process flooding connects
#: faster than a real login proves its engine (milliseconds) can still evict
#: one; at 512 a flood has to be four times faster than at 128 (Status)
MAX_PENDING_LOGINS = 512

#: Seconds a connection has to prove its engine (startup through the token or
#: scramble check) before it is cut: a half-open login holds a slot this long at most
PRE_PROOF_TIMEOUT = 5.0

#: Logins one proven engine may have IN PROGRESS at once (from its proof to
#: the database's login, never its open sessions): one past it waits its turn,
#: within the login's timeout, so one tenant's logins cannot hold up another's
MAX_ENGINE_LOGINS = 32

#: Logins one proven engine may have WAITING for one of its places: past it a
#: new login is refused ``busy`` at once, so one engine cannot pile up sockets
#: (each held until its login timeout) on the proxy every tenant shares
MAX_ENGINE_WAITERS = 256

#: When the login under way must be done (the loop's clock), set by its terminator or Test
#: (:func:`login_budget`): each address :meth:`LoginLane.open` dials waits at most what is left
_LOGIN_DEADLINE: 'contextvars.ContextVar[Optional[float]]' = contextvars.ContextVar('login_deadline', default=None)


@contextlib.contextmanager
def login_budget(seconds: float) -> Iterator[None]:
    """
    The login started inside it must be done within ``seconds``: the addresses it dials share that.

    A terminator holds one around its whole login (``LOGIN_TIMEOUT``), a
    connection's Test around each tier's: an address that does not answer
    waits its own bound (the type's connect timeout, else
    :data:`CONNECT_TIMEOUT`) or what is left, whichever is less, so its
    failure is the address's (the next host tried while there is time),
    never the whole login cut from outside.

    Args:
        seconds: The budget.
    """
    token = _LOGIN_DEADLINE.set(asyncio.get_running_loop().time() + seconds)
    try:
        yield
    finally:
        _LOGIN_DEADLINE.reset(token)


#: PBKDF2 derivations the lane runs at once, for every login it makes (a node's
#: or a connection Test's), so its logins never take the shared pool's every worker
MAX_DERIVATIONS = 4

#: The largest root certificate a connection may carry (PEM text); a client certificate chain too
MAX_ROOTCERT = 64 * 1024

#: The largest client key a connection may carry (PEM text, a secret field): RSA-4096 is about 3.3 KB, and
#: the whole sealed secret must fit every keyring (the hosted one keeps 49,120 bytes, the OSS file 65,536)
MAX_CLIENT_KEY = 32 * 1024

_log = logging.getLogger(__name__)

#: The longest options a postgres connection may carry (``options``, libpq's PGOPTIONS), in bytes
MAX_OPTIONS = 1024

#: libpq's target_session_attrs, the values a postgres connection's targetSessionAttrs takes
TARGET_SESSION_ATTRS = ('any', 'read-write', 'read-only', 'primary', 'standby', 'prefer-standby')

#: A setting's name in a connection's options: a GUC's, a custom one's (``app.mode``) included
_OPTION_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_.]*')

#: How many revoked engines and forgotten controls the lane remembers, to
#: refuse a login that was in progress when one of them was cut
_CUTS_KEPT = 10_000

# =============================================================================
# REFUSALS
# =============================================================================


class LoginRefused(Exception):
    """
    A login the lane refuses, with a stable code and a message safe to show the node.

    Attributes:
        code: The refusal's code (``bad_user``, ``not_held``, ``database_not_allowed`` ...).
        message: What the node is told. Never a password, a token or the
            upstream's real user.
    """

    def __init__(self, code: str, message: str) -> None:
        """
        Build a refusal.

        Args:
            code: The refusal's code.
            message: What the node is told.
        """
        super().__init__(f'{code}: {message}')
        self.code = code
        self.message = message


# =============================================================================
# TLS
# =============================================================================


@dataclass(frozen=True)
class TlsPolicy:
    """
    How a terminator protects the hop to the database.

    Attributes:
        mode: One of :data:`SSLMODES`.
        context: The context to wrap the socket with; None for ``disable``.
        server_hostname: The name to send and, for ``verify-full``, to check.
        client_cert: True when the context carries the connection's client
            certificate: TLS is then required whatever the mode (``prefer``
            included), never a fall back to plaintext without the certificate.
    """

    mode: str
    context: Optional[ssl.SSLContext] = field(default=None, repr=False, compare=False)
    server_hostname: Optional[str] = None
    client_cert: bool = False

    @property
    def wants(self) -> bool:
        """True when TLS is to be asked for (every mode but ``disable``)."""
        return self.mode != 'disable'

    @property
    def needs(self) -> bool:
        """True when an upstream that cannot do TLS is refused: a mode that needs it, or a client certificate."""
        return self.mode in _NEEDS_TLS or self.client_cert

    @property
    def missing_tls(self) -> str:
        """What a login is told when the database answers without TLS and :attr:`needs` holds."""
        if self.client_cert and self.mode not in _NEEDS_TLS:
            return NO_TLS_FOR_CLIENT_CERT
        return NO_TLS

    @staticmethod
    def mode_for(
        addresses: Iterable[IPAddress],
        sslmode: Optional[str],
        hosted: bool,
        rootcert: Optional[str] = None,
        client: Optional['ClientCert'] = None,
    ) -> str:
        """
        The sslmode one upstream's hop uses (R75; D5): :meth:`for_upstream`'s rule, with no context built.

        Args:
            addresses: The checked addresses the host resolved to.
            sslmode: The connection's ``sslmode`` field, or None.
            hosted: True on the hosted (SaaS) server.
            rootcert: The connection's ``sslrootcert`` field (PEM), or None.
            client: The connection's client certificate, or None.

        Returns:
            One of :data:`SSLMODES`.

        Raises:
            LoginRefused: ``bad_sslmode`` for a value that is no sslmode, or a
                client certificate with ``disable`` or ``allow``.
        """
        mode = sslmode or 'prefer'
        if mode not in SSLMODES:
            raise LoginRefused('bad_sslmode', f"The connection's sslmode {mode!r} is not one of {', '.join(SSLMODES)}")
        # A client certificate is presented on TLS only: a mode that may not use it would drop it unsaid
        if client is not None and mode in ('disable', 'allow'):
            raise LoginRefused('bad_sslmode', f'A client certificate needs TLS: sslmode {mode} may not use it')
        if hosted and any(address.is_global for address in addresses):
            mode = 'verify-full'
        # A root certificate given with require means the CA is checked, as libpq reads it
        if mode == 'require' and rootcert:
            mode = 'verify-ca'
        return mode

    @classmethod
    def for_upstream(
        cls,
        host: str,
        addresses: Iterable[IPAddress],
        sslmode: Optional[str],
        hosted: bool,
        rootcert: Optional[str] = None,
        client: Optional['ClientCert'] = None,
        roots: OperatorRoots = OperatorRoots(),
    ) -> 'TlsPolicy':
        """
        The policy for one upstream (R75; D5).

        On a hosted server, an upstream with any public address is
        ``verify-full``, whatever the connection says: plaintext to a public
        host is refused. Otherwise (a private upstream, or any upstream on
        OSS) the connection's ``sslmode`` holds, ``prefer`` when it names none.
        ``allow`` asks for TLS first, as ``prefer`` does (the safer order).
        With a client certificate, TLS is required in every mode: a database
        that answers without it is refused, never logged in to in plaintext
        without the certificate (:attr:`needs`).

        A connection's ``sslrootcert`` (PEM) is trusted IN ADDITION to the
        system's roots where the certificate is checked (``verify-ca``,
        ``verify-full``): a provider's own CA (RDS, Cloud SQL, Supabase).

        Args:
            host: The connection's host, as written (checked against the certificate under ``verify-full``).
            addresses: The checked addresses it resolved to.
            sslmode: The connection's ``sslmode`` field, or None.
            hosted: True on the hosted (SaaS) server.
            rootcert: The connection's ``sslrootcert`` field (PEM), or None.
            client: The connection's client certificate (``sslcert``,
                ``sslkey``, ``sslpassword``), presented on the TLS hop; None for none.
            roots: The operator's CA bundles (``trust.operator_roots``),
                trusted beside the system's where the certificate is checked.

        Returns:
            The policy.

        Raises:
            LoginRefused: ``bad_sslmode`` for a value that is no sslmode, or a
                client certificate with ``disable`` or ``allow`` (which may
                not use TLS); ``bad_sslrootcert`` for a root certificate that
                does not load; ``bad_sslcert`` for a client certificate and
                key that do not.
        """
        mode = cls.mode_for(addresses, sslmode, hosted, rootcert, client)
        return cls.of(host, mode, _context(mode, rootcert, client, roots), client is not None)

    @classmethod
    def of(cls, host: str, mode: str, context: Optional[ssl.SSLContext], client_cert: bool) -> 'TlsPolicy':
        """
        The policy for one host, its mode and context already fixed.

        Args:
            host: The connection's host, as written.
            mode: One of :data:`SSLMODES` (:meth:`mode_for`).
            context: The mode's context (None for ``disable``).
            client_cert: True when the context carries the connection's client certificate.

        Returns:
            The policy: the host's name sent (and checked under ``verify-full``) unless ``disable``.
        """
        return cls(mode, context, host if mode != 'disable' else None, client_cert)


def _context(
    mode: str,
    rootcert: Optional[str] = None,
    client: Optional['ClientCert'] = None,
    roots: OperatorRoots = OperatorRoots(),
) -> Optional[ssl.SSLContext]:
    """
    The SSL context for one sslmode.

    Args:
        mode: One of :data:`SSLMODES`.
        rootcert: PEM certificates trusted beside the system's roots, where the certificate is checked.
        client: The connection's client certificate and key, presented to the database; None for none.
        roots: The operator's CA bundles, trusted beside the system's roots.

    Returns:
        ``verify-full``: the default context, the certificate and its name
        checked. ``verify-ca``: the certificate checked, not its name. The
        others that use TLS: encryption with no check. ``disable``: None.

    Raises:
        LoginRefused: ``bad_sslrootcert`` when the root certificate does not
            load, ``bad_sslcert`` when the client certificate and key do not.
    """
    if mode == 'disable':
        return None
    custom_root = bool(rootcert) and mode in ('verify-ca', 'verify-full')
    # Without a root certificate or a client certificate of its own, a login
    # shares the mode's one context, built once (loading the system's roots
    # costs milliseconds on the proxy's loop); one with either gets a context
    # of its own, never shared: a client key must never serve another login
    if not custom_root and client is None:
        # Keyed by the certificates the roots hold too: OperatorRoots compares its paths only, and two
        # snapshots of one path read at different times may hold different CAs
        key = (mode, roots, roots.pem)
        shared = _SHARED_CONTEXTS.get(key)
        if shared is None:
            shared = _SHARED_CONTEXTS[key] = _build_context(mode, roots)
        return shared
    context = _build_context(mode, roots)
    if custom_root:
        _load_rootcert(context, rootcert)
    if client is not None:
        problem = load_client_cert(context, client)
        if problem is not None:
            raise LoginRefused('bad_sslcert', problem)
    return context


def _load_rootcert(context: ssl.SSLContext, rootcert: Any) -> None:
    """
    Trust a connection's root certificate (PEM) in one login's own context, beside the system's roots.

    Args:
        context: The login's own context (never a shared one).
        rootcert: The connection's ``sslrootcert`` field.

    Raises:
        LoginRefused: ``bad_sslrootcert`` when it does not load.
    """
    if not isinstance(rootcert, str) or len(rootcert) > MAX_ROOTCERT:
        raise LoginRefused('bad_sslrootcert', rootcert_problem(rootcert) or 'sslrootcert is not usable')
    # Text holding a non-ASCII character is refused by the loader with a TypeError
    try:
        context.load_verify_locations(cadata=rootcert)
    except (ssl.SSLError, ValueError, TypeError):
        raise LoginRefused('bad_sslrootcert', 'sslrootcert is not the PEM text of a certificate') from None


@dataclass(frozen=True)
class ClientCert:
    """
    A connection's client certificate for its database (libpq's sslcert, sslkey and sslpassword).

    Attributes:
        cert: The certificate chain's PEM text.
        key: The private key's PEM text, exactly as given (encrypted or not). Never printed.
        password: The key's password; empty for an unencrypted key. Never printed.
    """

    cert: str
    key: str = field(repr=False)
    password: str = field(default='', repr=False)


def load_client_cert(context: ssl.SSLContext, client: ClientCert) -> Optional[str]:
    """
    Load a client certificate and its key into one login's context (:func:`load_client_certs` for one context).

    Args:
        context: The login's own context (never a shared one).
        client: The certificate, the key and its password.

    Returns:
        None when both loaded; else a sentence naming the fields, never their text.
    """
    return load_client_certs((context,), client)


def load_client_certs(contexts: Sequence[ssl.SSLContext], client: ClientCert) -> Optional[str]:
    """
    Load a client certificate and its key into one login's contexts, through files written once that exist only while they load.

    Python's ``ssl`` module loads a certificate chain and a private key from
    files only: ``SSLContext.load_cert_chain`` takes paths, and the standard
    library (the dist's CPython 3.12) has no in-memory form for them
    (``cadata`` exists for trusted roots alone). So the two are written ONCE
    to a directory made for this one login (``mkdtemp``: owner-only on POSIX,
    in the user's own temp folder on Windows), each file created exclusively
    with owner-only mode, the key exactly as given (an encrypted key stays
    encrypted on disk; its password goes to the loader, never a decrypted
    copy), and loaded into each of the login's contexts (one per sslmode its
    hosts use). Both files and the directory are removed in a ``finally``,
    on every path: a load that fails, and one interrupted (a cancelled
    login). Each removal is its own: a file that will not go never keeps the
    other on disk, and a failure is logged naming the path, never what it
    held. The password is passed as a callable, so OpenSSL never prompts on
    a console for an encrypted key given none. Temporary storage that
    refuses the files (no space, no permission) is a refusal too, never an
    error escaping the login: whatever was written is still removed.

    This blocks (files, and the key's decryption): a login calls it off the
    proxy's loop (:meth:`LoginLane.upstream_for`, :func:`_client_contexts`).

    Args:
        contexts: The login's own contexts (never a shared one).
        client: The certificate, the key and its password.

    Returns:
        None when both loaded into every context; else a sentence naming the fields, never their text.
    """
    for name, text, most in (('sslcert', client.cert, MAX_ROOTCERT), ('sslkey', client.key, MAX_CLIENT_KEY)):
        if not isinstance(text, str) or not text.strip():
            return f'{name} is the PEM text of a client certificate and sslkey of its key, both or neither'
        if len(text) > most:
            return f'{name} is over {most // 1024} KB'
    unwritable = "sslcert and sslkey could not be prepared for loading: the proxy's temporary storage refused them"
    try:
        directory = tempfile.mkdtemp(prefix='rr-login-cert-')
    except OSError:
        return unwritable
    paths = [os.path.join(directory, 'client.crt'), os.path.join(directory, 'client.key')]
    try:
        try:
            for path, text in zip(paths, (client.cert, client.key)):
                handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0), 0o600)
                with os.fdopen(handle, 'wb') as out:
                    out.write(text.encode('utf-8'))
        except OSError:
            return unwritable
        password = client.password or ''
        try:
            for context in contexts:
                context.load_cert_chain(paths[0], paths[1], password=lambda: password)
        except (ssl.SSLError, ValueError, TypeError, OSError):
            return (
                'sslcert and sslkey do not load as a client certificate and its key '
                '(an encrypted key needs its sslpassword, and the two must match)'
            )
        return None
    finally:
        _remove_cert_directory(directory, paths)


def _remove_cert_directory(directory: str, paths: Iterable[str]) -> None:
    """
    Remove a client certificate's files, each on its own, then their directory; a failure is logged naming the path only.

    Args:
        directory: The directory made for one login.
        paths: The files that may be in it.
    """
    for path in paths:
        try:
            os.remove(path)
        except FileNotFoundError:
            continue
        except OSError:
            _log.error('The login lane could not remove its client certificate file %s', path)
    try:
        os.rmdir(directory)
    except OSError:
        _log.error('The login lane could not remove its client certificate directory %s', directory)


def _client_contexts(
    modes: Iterable[str], rootcert: Optional[str], client: ClientCert, roots: OperatorRoots
) -> Dict[str, ssl.SSLContext]:
    """
    One login's own contexts, one per sslmode its hosts use, each holding the client certificate written once.

    Blocking (the system's roots, the files, the key's decryption): run on
    the worker pool, never on the proxy's loop. Every context is the login's
    own, never a shared one: the hosts of one login that use the same mode
    share its context, and no other login ever does.

    Args:
        modes: The modes the login's hosts use (:meth:`TlsPolicy.mode_for`); never ``disable``.
        rootcert: The connection's ``sslrootcert`` (PEM), trusted where the certificate is checked; None for none.
        client: The connection's client certificate.
        roots: The operator's CA bundles.

    Returns:
        ``{mode: context}``.

    Raises:
        LoginRefused: ``bad_sslrootcert`` when the root certificate does not
            load, ``bad_sslcert`` when the client certificate and key do not.
    """
    contexts: Dict[str, ssl.SSLContext] = {}
    for mode in dict.fromkeys(modes):
        context = _build_context(mode, roots)
        if rootcert and mode in ('verify-ca', 'verify-full'):
            _load_rootcert(context, rootcert)
        contexts[mode] = context
    problem = load_client_certs(list(contexts.values()), client)
    if problem is not None:
        raise LoginRefused('bad_sslcert', problem)
    return contexts


#: The one context per mode and operator bundle snapshot (its paths and the certificates read from them), for
#: logins with no root or client certificate of their own (never holds a connection's root)
_SHARED_CONTEXTS: Dict[Tuple[str, OperatorRoots, str], ssl.SSLContext] = {}


def _build_context(mode: str, roots: OperatorRoots) -> ssl.SSLContext:
    """
    A new SSL context for one sslmode that uses TLS: the system's roots and the operator's (``trust.verified_context``).

    Args:
        mode: One of :data:`SSLMODES` but ``disable``.
        roots: The operator's CA bundles.

    Returns:
        ``verify-full``: the certificate and its name checked. ``verify-ca``:
        the certificate checked, not its name. Others: encryption, no check.
    """
    context = verified_context(roots)
    if mode == 'verify-full':
        return context
    context.check_hostname = False
    if mode != 'verify-ca':
        context.verify_mode = ssl.CERT_NONE
    return context


# =============================================================================
# THE UPSTREAM
# =============================================================================


@dataclass(frozen=True)
class Upstream:
    """
    The database one login reaches, and how.

    Attributes:
        protocol: The listener's protocol (``postgres``, ``mysql``, ``mariadb``).
        host: The connection's host, as written.
        port: The connection's port.
        addresses: The addresses the destination check let through, in order.
        user: The database user the proxy logs in as: the connection's, or its read-only one.
        password: That user's password. Never printed.
        database: The database the driver named.
        tls: The TLS policy for the hop.
        engine_id: The engine the session belongs to.
        control_id: The control the label names (``=control/<hex>``).
        row_id: The keyring row the grant was read from (``Grant.row_id``),
            or empty: what :meth:`LoginLane.close_row` finds the session by.
        connect_timeout: The type's own connect timeout (``timeouts.connect``),
            or None for the lane's: a database slow to accept.
        options: A postgres connection's options (``options``, libpq's
            PGOPTIONS), checked (:func:`options_problem`); empty for none.
        target_session_attrs: Which server of a host list will do (libpq's
            target_session_attrs, one of :data:`TARGET_SESSION_ATTRS`).
        alternates: A postgres host list's other hosts, in order, each its own
            upstream (its addresses and TLS policy): the terminator tries them
            after this one, as libpq tries a host list; empty for one host.
    """

    protocol: str
    host: str
    port: int
    addresses: Tuple[IPAddress, ...]
    user: str
    password: str = field(repr=False)
    database: str = ''
    tls: TlsPolicy = field(default_factory=lambda: TlsPolicy('disable'))
    engine_id: str = ''
    control_id: str = ''
    row_id: str = ''
    connect_timeout: Optional[float] = None
    options: str = ''
    target_session_attrs: str = 'any'
    alternates: Tuple['Upstream', ...] = field(default=(), repr=False)


# =============================================================================
# THE LANE
# =============================================================================


class LoginLane:
    """
    The checks and the session table every terminator shares. It runs on the proxy's loop.

    Args:
        identity: The proxy's identity (engines, grants).
        types: The credential types the proxy serves.
        allow_private: Whether a private upstream address is allowed (OSS: yes; hosted: no).
        hosted: True on the hosted server: a public upstream must be ``verify-full``.
        extra_refused: The cluster's own ranges (pods, services), refused as well (R98 item 32).
        resolver: ``socket.getaddrinfo``'s shape, for tests.
        connect_timeout: Seconds to reach one upstream address.
        roots: The operator's CA bundles (``trust.operator_roots``): a
            database's certificate a corporate CA signed is trusted, as on the
            relays.

    The lane connects DIRECT, never through the operator's proxy: unlike the
    HTTP and gRPC relays, it reads no ``HTTPS_PROXY``, ``ALL_PROXY`` or
    ``NO_PROXY``. The clients the database nodes used before the conversion
    (libpq, PyMySQL, mysql-connector) never read a proxy variable, so a login
    went direct; tunnelling it would refuse logins that work (a proxy that
    allows CONNECT to 443 only, as Squid's default does; an ``ALL_PROXY``
    of socks5 set for other tools).
    """

    def __init__(
        self,
        identity: Identity,
        types: CredentialTypes,
        *,
        allow_private: bool,
        hosted: bool,
        extra_refused: Iterable[str] = (),
        resolver: Callable[..., Any] = socket.getaddrinfo,
        connect_timeout: float = CONNECT_TIMEOUT,
        roots: OperatorRoots = OperatorRoots(),
    ) -> None:
        """Build the lane; it holds no socket until a terminator tracks one."""
        self._identity = identity
        self._types = types
        self._allow_private = allow_private
        self._hosted = hosted
        self._extra_refused = tuple(extra_refused)
        self._resolver = resolver
        self._connect_timeout = connect_timeout
        self._roots = roots
        self._by_engine: Dict[str, Set[asyncio.StreamWriter]] = {}
        self._by_control: Dict[str, Set[asyncio.StreamWriter]] = {}
        # Sessions by the keyring row their grant came from (only those from one)
        self._by_row: Dict[str, Set[asyncio.StreamWriter]] = {}
        # Revocations, by epoch: a login records the epoch before its engine
        # is proven, and track() refuses it if its engine, control or row was cut since
        self._epoch = 0
        self._cut_engine: Dict[str, int] = {}
        self._cut_control: Dict[str, int] = {}
        self._cut_row: Dict[str, int] = {}
        # Logins in progress: not yet proven (all listeners), and per proven engine
        self._pending: Dict[int, asyncio.StreamWriter] = {}
        self._pending_seq = 0
        self._engine_gates: Dict[str, List[Any]] = {}
        # Every login's key derivation, a run's or a Test's, at most MAX_DERIVATIONS at once
        self._derivations = asyncio.Semaphore(MAX_DERIVATIONS)

    # -------------------------------------------------------------------------
    # The engine
    # -------------------------------------------------------------------------

    async def engine_by_token(self, token: Optional[str], peer: Optional[str]) -> EngineRef:
        """
        The engine whose per-launch token a driver sent as its password.

        Args:
            token: The password the driver sent.
            peer: The address the driver connects from.

        Returns:
            The engine.

        Raises:
            LoginRefused: The identity's code (``unknown_engine``) when no engine of this server has that token.
        """
        try:
            return await self._identity.engine_for(token or None, peer)
        except IdentityError as error:
            raise LoginRefused(error.code, str(error)) from None

    async def engine_by_check(self, peer: Optional[str], check: Callable[[bytes], bool]) -> EngineRef:
        """
        The one engine whose stored SHA-256 of its token passes a protocol's scramble check.

        Args:
            peer: The address the driver connects from.
            check: Takes an engine's stored digest, True when the scramble was made from it.

        Returns:
            The engine.

        Raises:
            LoginRefused: ``unknown_engine`` when none, or more than one, passes.
        """
        try:
            return await self._identity.engine_matching(peer, check)
        except IdentityError as error:
            raise LoginRefused(error.code, str(error)) from None

    # -------------------------------------------------------------------------
    # The login
    # -------------------------------------------------------------------------

    def login_type(self, protocol: str, name: str) -> CredentialType:
        """
        The login type a login user names, which must speak the listener's protocol.

        Args:
            protocol: The listener's protocol.
            name: The type part of the login user.

        Returns:
            The type.

        Raises:
            LoginRefused: ``unknown_type`` when the proxy serves no such login type for this protocol.
        """
        ctype = self._types.get(name)
        if ctype is None or getattr(ctype, 'protocol', None) != protocol:
            raise LoginRefused('unknown_type', f'There is no {protocol} connection type named {name!r}')
        return ctype

    async def authorize(self, protocol: str, user: str, database: str, engine: EngineRef) -> Tuple[Grant, Upstream]:
        """
        Resolve one login: its grant, the user to log in as, and where.

        Args:
            protocol: The listener's protocol.
            user: The login user the driver sent: ``<type>/<label>/<binding>``
                inside a request, ``<type>/<label>/-`` for a hooked
                connection opened outside one, or ``<type>/<label>`` for an
                unhooked one (R396). A driver's login carries nothing but its
                user and password (the password is the engine's proof), so
                the binding rides in the user.
            database: The database the driver named.
            engine: The engine the login was proven to come from.

        Returns:
            ``(grant, upstream)``.

        Raises:
            LoginRefused: ``bad_user`` (not ``<type>/<label>[/<binding>]``), ``unknown_type``,
                ``bad_label``, the identity's codes (``not_held``,
                ``no_binding``, ``not_bound``, a scope outside the approval
                ...), ``database_not_allowed``,
                ``no_scope``, ``no_read_user``, ``no_login``, ``no_origin``,
                ``bad_origin``, ``bad_destination``, ``bad_sslmode``.
        """
        # Step 1: the login user names a type, a label and its binding part:
        # '/' is in no label part and in no binding. Three states (R396):
        # <type>/<label>/<binding> is hooked inside a request,
        # <type>/<label>/- hooked engine-level work (label.NO_BINDING), and
        # <type>/<label> unhooked (a node's own engine built from db_url())
        name, slash, text = (user or '').partition('/')
        if not slash or not name or not text:
            raise LoginRefused('bad_user', 'The login user is not <type>/<label>')
        text, separator, binding_text = text.partition(BINDING_SEPARATOR)
        if separator and not binding_text:
            raise LoginRefused('bad_user', 'The login user is not <type>/<label>/<binding>')
        ctype = self.login_type(protocol, name)
        try:
            label = parse_label(text)
            binding = parse_binding(binding_text) if separator else None
        except LabelError:
            raise LoginRefused('bad_label', 'The login user does not carry a well-formed label, or binding') from None

        # Step 2: the grant: the engine must hold the label's control, inside a
        # request of that control (R396), within the approval
        try:
            grant = await self._identity.grant(engine.with_binding(binding, name), label, name)
        except IdentityError as error:
            raise LoginRefused(error.code, str(error)) from None

        # Steps 3 and 4: the database the connection allows, and the tier (admit)
        tier = self.admit(grant, database)
        upstream = await self.upstream_for(ctype, grant, protocol, database, tier, engine_id=engine.engine_id)
        return grant, upstream

    def admit(self, grant: Grant, database: str) -> str:
        """
        Whether a login on a grant may reach a database, and as which user: steps 3 and 4 of :meth:`authorize`.

        The one decision a node's login and a connection's Test both take
        (``connection_test``), so a Test never logs in where a run could not.

        Args:
            grant: The grant: its targets (the databases the connection
                allows of those asked) and its scopes (the tier names).
            database: The database to log in to.

        Returns:
            The tier: ``write`` (the connection's user) when the grant holds
            it, else ``read`` (its read-only user).

        Raises:
            LoginRefused: ``tier_name_database`` (a tier's name as a
                database), ``database_not_allowed``, ``no_scope``.
        """
        # Step 3: the database must be one the connection allows (D1), always:
        # a node declares its database as a target, and a connection that
        # allows none reaches none. Postgres fixes it for the connection; on
        # MySQL this holds at login only (a later USE is SQL, which the lane
        # does not parse: the database user's own grants are the boundary)
        if database in LOGIN_TIERS:
            raise LoginRefused('tier_name_database', LOGIN_TIER_REFUSAL)
        if not database or database not in grant.targets:
            raise LoginRefused('database_not_allowed', f'The connection does not allow the database {database!r}')

        # Step 4: the tier: write logs in as the connection's user, read as its
        # read-only user, never falling back to the write user (R75)
        if WRITE_SCOPE in grant.scopes:
            return WRITE_SCOPE
        if READ_SCOPE in grant.scopes:
            return READ_SCOPE
        raise LoginRefused('no_scope', 'The approval grants neither read nor write')

    async def derive(self, work: Callable[[], bytes]) -> bytes:
        """
        A login's key derivation (SCRAM's PBKDF2) on the worker pool, at most :data:`MAX_DERIVATIONS` at once.

        Every login the lane makes derives here, a node's or a connection
        Test's. A derivation keeps its slot until its worker is done, even
        when its login is cut meanwhile (a running worker cannot be stopped),
        so the lane never has more than that many workers busy.

        Args:
            work: The derivation, run on the worker pool.

        Returns:
            What it returns.
        """
        await self._derivations.acquire()
        future = asyncio.get_running_loop().run_in_executor(None, work)
        future.add_done_callback(lambda _: self._derivations.release())
        return await asyncio.shield(future)

    async def upstream_for(
        self, ctype: CredentialType, grant: Grant, protocol: str, database: str, tier: str, *, engine_id: str = ''
    ) -> Upstream:
        """
        Where one login on a grant goes, and as whom: the tier's user, the checked addresses, the TLS policy.

        The second half of :meth:`authorize`, and what a connection's Test
        logs in with (``connection_test``), so a Test reaches the database
        exactly as a run does.

        Args:
            ctype: The connection's login type.
            grant: The grant: its fields, its origin, its keyring row.
            protocol: The listener's protocol.
            database: The database to log in to.
            tier: ``write`` (the connection's user) or ``read`` (its
                read-only user), never one for the other (R75).
            engine_id: The engine the session belongs to; none for a Test.

        Returns:
            The upstream.

        Raises:
            LoginRefused: ``no_login``, ``no_read_user``, ``bad_login``,
                ``no_origin``, ``bad_origin``, ``bad_destination`` (one host
                the destination check refuses, a host list's naming the
                field only), ``upstream_unreachable`` (no host of a list
                resolves), ``bad_sslmode``, ``bad_sslcert``, ``bad_options``
                (:func:`options_problem`), ``bad_target_session_attrs``.
        """
        name = ctype.name
        if tier == WRITE_SCOPE:
            login_tier, missing = ctype.login, 'no_login'
        else:
            login_tier, missing = ctype.read_tier, 'no_read_user'
        # A password may be empty (a database that trusts its user, as libpq
        # logs in with none); the user may not. A postgres database that asks
        # for a password the connection lacks is refused by the terminator
        # with nothing sent (postgres.NO_PASSWORD, libpq's "no password
        # supplied"); MySQL sends its empty proof, as its own clients do, since
        # an account with no password is checked through the same exchange
        try:
            login_user = login_tier.user.render(grant.value) if login_tier is not None else ''
        except FieldMissing:
            login_user = ''
        try:
            login_password = login_tier.password.render(grant.value) if login_tier is not None else ''
        except FieldMissing:
            login_password = ''
        if not login_user:
            what = 'read-only user' if missing == 'no_read_user' else 'user'
            raise LoginRefused(missing, f'The {name} connection has no {what}')
        # A NUL ends a field in both wire protocols: in the user it would start
        # a parameter of its own (replication=database), so none is sent
        if '\x00' in login_user or '\x00' in login_password:
            raise LoginRefused('bad_login', f"The {name} connection's user or password holds a NUL character")

        # Step 5: where: the connection's host (or a postgres host list, in
        # order), each resolved once through the destination check, on the
        # worker pool (a DNS lookup blocks). Every host is checked before any
        # is tried: one the check refuses (a rule) refuses the login. A name
        # that does not resolve is skipped, as libpq skips a host it cannot
        # reach, so a retired replica does not take the login down
        hosts = _hosts_and_ports(grant.origin, protocol, name)
        loop = asyncio.get_running_loop()
        resolved: List[Tuple[str, int, List[IPAddress]]] = []
        unresolved: Optional[DestinationRefused] = None
        for host, port in hosts:
            try:
                addresses = await loop.run_in_executor(
                    None,
                    functools.partial(
                        resolve_destination,
                        host,
                        port,
                        resolver=self._resolver,
                        allow_private=self._allow_private,
                        extra_refused=self._extra_refused,
                    ),
                )
            except NameUnresolved as error:
                unresolved = unresolved or error
                continue
            except DestinationRefused as error:
                # The operator's log keeps the whole refusal (the host, the address it resolved to); the node is
                # told the class (R493). One host: its own sentence, as before. A list: the field, never which host
                _log.warning('The login lane refused a host of the %s connection: %s', name, error)
                if len(hosts) == 1:
                    raise LoginRefused(
                        'bad_destination', f'The {name} connection: the server does not reach its host: {error.kind}'
                    ) from None
                raise LoginRefused(
                    'bad_destination', f"The {name} connection's host list names a host the server does not reach"
                ) from None
            resolved.append((host, port, addresses))
        if not resolved:
            if len(hosts) == 1 and unresolved is not None:
                # The resolver's own error to the operator's log, the class to the node (R493)
                _log.warning('The login lane could not resolve the host of the %s connection: %s', name, unresolved)
                raise LoginRefused('bad_destination', f'The {name} connection: {unresolved.kind}')
            raise LoginRefused('upstream_unreachable', f"No host of the {name} connection's host list resolves")

        # Step 6: each host's TLS policy (its name checked under verify-full,
        # a hosted server's public address made verify-full), with the
        # connection's own root and client certificates (in this login's
        # contexts only, never a shared one). A client certificate is written
        # once for the whole login, whatever its hosts, and on the worker
        # pool: files, the system's roots and the key's decryption block, and
        # never on the proxy's loop
        rootcert = grant.value('sslrootcert') or None
        client = client_cert_of(grant.value)
        sslmode = grant.value('sslmode')
        if client is None:
            policies = [
                TlsPolicy.for_upstream(host, addresses, sslmode, self._hosted, rootcert, None, self._roots)
                for host, _, addresses in resolved
            ]
        else:
            modes = [
                TlsPolicy.mode_for(addresses, sslmode, self._hosted, rootcert, client) for _, _, addresses in resolved
            ]
            contexts = await loop.run_in_executor(
                None, functools.partial(_client_contexts, modes, rootcert, client, self._roots)
            )
            policies = [TlsPolicy.of(host, mode, contexts[mode], True) for (host, _, _), mode in zip(resolved, modes)]

        # Step 7: a postgres connection's options, the StartupMessage's options
        # parameter as libpq sends PGOPTIONS: the owner's only (the node pins its own empty),
        # sent as saved, never stripped: a value's last escaped space (``\ ``) is the value's own
        options = (grant.value('options') or '') if protocol == 'postgres' else ''
        if not options.strip():
            options = ''
        if options:
            problem = options_problem(options)
            if problem is not None:
                raise LoginRefused('bad_options', problem)

        # Step 8: which of a host list's servers will do (libpq's target_session_attrs)
        attrs = ((grant.value('targetSessionAttrs') or '').strip() or 'any') if protocol == 'postgres' else 'any'
        if attrs not in TARGET_SESSION_ATTRS:
            raise LoginRefused(
                'bad_target_session_attrs',
                f"The {name} connection's targetSessionAttrs is not one of {', '.join(TARGET_SESSION_ATTRS)}",
            )

        # The first host is the upstream; the rest, in order, the ones the terminator tries after it
        upstreams = [
            Upstream(
                protocol=protocol,
                host=host,
                port=port,
                addresses=tuple(addresses),
                user=login_user,
                password=login_password,
                database=database,
                tls=tls,
                engine_id=engine_id,
                control_id=grant.control_id,
                row_id=grant.row_id,
                connect_timeout=ctype.timeouts.connect,
                options=options,
                target_session_attrs=attrs,
            )
            for (host, port, addresses), tls in zip(resolved, policies)
        ]
        return dataclasses.replace(upstreams[0], alternates=tuple(upstreams[1:]))

    # -------------------------------------------------------------------------
    # The connection
    # -------------------------------------------------------------------------

    def host_bound(self, upstream: Upstream) -> Optional[float]:
        """
        Seconds one host may take to finish its login once its TCP connection is up, or None when the login's budget is nearer.

        libpq's connect_timeout is per host: a host that accepts and then
        stalls (in its TLS handshake, its startup or its authentication) is
        given up on and the next one tried, never left to hold the whole
        login. The post-connect phase gets the same bound :meth:`open` gives
        each address (the type's connect timeout, else the lane's) within
        what is left of the login's budget (:func:`login_budget`). When what
        is left is the nearer, None: the login's own bound (the terminator's
        timeout, a Test's) cuts it at that moment, as before.

        Args:
            upstream: The host about to log in, its TCP connection open.

        Returns:
            The seconds, or None.
        """
        wait = upstream.connect_timeout or self._connect_timeout
        deadline = _LOGIN_DEADLINE.get()
        if deadline is not None and deadline - asyncio.get_running_loop().time() <= wait:
            return None
        return wait

    async def open(self, upstream: Upstream) -> Tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """
        A plain TCP connection to the first checked address that answers.

        The connection goes to an address the destination check let through,
        never to the name again, so DNS cannot change the answer in between.

        Args:
            upstream: The upstream :meth:`authorize` named.

        Returns:
            ``(reader, writer)``.

        Raises:
            LoginRefused: ``upstream_unreachable`` when no address answers in time.
        """
        loop = asyncio.get_running_loop()
        deadline = _LOGIN_DEADLINE.get()
        for address in upstream.addresses:
            # the type's own connect timeout, where its database is slow to accept,
            # within what is left of the login's budget (login_budget)
            wait = upstream.connect_timeout or self._connect_timeout
            if deadline is not None:
                left = deadline - loop.time()
                if left <= 0:
                    break
                wait = min(wait, left)
            try:
                return await asyncio.wait_for(asyncio.open_connection(str(address), upstream.port), timeout=wait)
            except (OSError, asyncio.TimeoutError):
                continue
        raise LoginRefused('upstream_unreachable', f'The database at {upstream.host}:{upstream.port} does not answer')

    # -------------------------------------------------------------------------
    # Sessions
    # -------------------------------------------------------------------------

    def epoch(self) -> int:
        """
        The revocation epoch now: a login takes it BEFORE its engine is proven and hands it to :meth:`track`.

        Returns:
            A number that grows with every :meth:`close_engine`, :meth:`close_control` and :meth:`close_row`.
        """
        return self._epoch

    @contextlib.contextmanager
    def pending_login(self, writer: asyncio.StreamWriter) -> Iterator[None]:
        """
        Hold a place among the :data:`MAX_PENDING_LOGINS` connections proving their engine.

        Never a refusal: when every place is held, the OLDEST pending
        connection is cut to make room. Idle sockets (a stranger's, or one
        tenant's) therefore cannot lock anyone out, since a real login proves
        its engine in milliseconds, while the file descriptors held stay bounded.

        Args:
            writer: The connection's writer, cut if it is the oldest when room is needed.
        """
        while len(self._pending) >= MAX_PENDING_LOGINS:
            oldest = next(iter(self._pending))
            _abort((self._pending.pop(oldest),))
        self._pending_seq += 1
        key = self._pending_seq
        self._pending[key] = writer
        try:
            yield
        finally:
            self._pending.pop(key, None)

    @contextlib.asynccontextmanager
    async def engine_login(self, engine_id: str) -> AsyncIterator[None]:
        """
        Hold one of a proven engine's :data:`MAX_ENGINE_LOGINS` places for the rest of its login, waiting for one.

        Never a refusal (the drivers do not retry): a login past the cap
        waits until one of the engine's logins ends, within the login's own
        timeout. One engine's logins never hold up another's.

        Args:
            engine_id: The engine the login was proven to come from.
        """
        gate = self._engine_gates.get(engine_id)
        if gate is None:
            gate = self._engine_gates[engine_id] = [asyncio.Semaphore(MAX_ENGINE_LOGINS), 0]
        # Every place taken and the queue full: refused now rather than one more socket held to the timeout
        if gate[1] >= MAX_ENGINE_LOGINS + MAX_ENGINE_WAITERS:
            raise LoginRefused('busy', 'This engine has too many logins waiting; try again')
        gate[1] += 1
        try:
            async with gate[0]:
                yield
        finally:
            gate[1] -= 1
            if gate[1] == 0 and self._engine_gates.get(engine_id) is gate:
                del self._engine_gates[engine_id]

    def track(
        self,
        engine_id: str,
        control_id: str,
        *writers: asyncio.StreamWriter,
        since: Optional[int] = None,
        row_id: str = '',
    ) -> Callable[[], None]:
        """
        Register a session's sockets, so a revocation, the end of a hold or a changed keyring row closes them.

        A login in progress is not yet tracked, so a revocation in that window
        would miss it: with ``since`` (the :meth:`epoch` taken before the
        engine was proven), a login whose engine, control or keyring row was
        cut since is refused here and its sockets are aborted.

        Args:
            engine_id: The engine the session belongs to.
            control_id: The control its label names.
            writers: Both sides' writers.
            since: The epoch the login began at.
            row_id: The keyring row its grant was read from (``Upstream.row_id``),
                or empty for none: then :meth:`close_row` never finds it.

        Returns:
            The call that unregisters them, for the session's own close.

        Raises:
            LoginRefused: ``revoked`` when the engine, the control or the row was cut since ``since``.
        """
        if since is not None and (
            self._cut_engine.get(engine_id, -1) > since
            or self._cut_control.get(control_id, -1) > since
            or (row_id and self._cut_row.get(row_id, -1) > since)
        ):
            _abort(writers)
            raise LoginRefused('revoked', "The connection's access was withdrawn during the login")
        tables = [(self._by_engine, engine_id), (self._by_control, control_id)]
        if row_id:
            tables.append((self._by_row, row_id))
        for table, key in tables:
            table.setdefault(key, set()).update(writers)

        def untrack() -> None:
            for table, key in tables:
                held = table.get(key)
                if held is None:
                    continue
                held.difference_update(writers)
                if not held:
                    del table[key]

        return untrack

    def close_engine(self, engine_id: str) -> None:
        """
        Cut every open session of an engine, at once: its token was revoked.

        Args:
            engine_id: The engine's id.
        """
        self._mark(self._cut_engine, engine_id)
        writers = self._by_engine.pop(engine_id, set())
        self._cut(writers, self._by_control)
        self._drop(writers, self._by_row)

    def close_control(self, control_id: str) -> None:
        """
        Cut every open session of a control: its hold ended, or its accounts changed.

        Args:
            control_id: The control's id (``=control/<hex>``).
        """
        self._mark(self._cut_control, control_id)
        writers = self._by_control.pop(control_id, set())
        self._cut(writers, self._by_engine)
        self._drop(writers, self._by_row)

    def close_row(self, row_id: str) -> None:
        """
        Cut every open session whose grant came from one keyring row: the row was deleted, or its secret, fields, scopes or status changed.

        A login in progress on that row is refused at :meth:`track`, as for
        :meth:`close_control`. Every change cuts, one that only widens what
        the row allows as well: the session logs in again under the row as it is now.

        Args:
            row_id: The row's id; an empty one cuts nothing.
        """
        if not row_id:
            return
        self._mark(self._cut_row, row_id)
        writers = self._by_row.pop(row_id, set())
        self._cut(writers, self._by_engine)
        self._drop(writers, self._by_control)

    def _mark(self, cuts: Dict[str, int], key: str) -> None:
        """
        Record a cut at a new epoch, for logins in progress; the oldest records go past :data:`_CUTS_KEPT`.

        Args:
            cuts: The engines', the controls' or the rows' records.
            key: The engine's, the control's or the row's id.
        """
        self._epoch += 1
        cuts.pop(key, None)
        cuts[key] = self._epoch
        while len(cuts) > _CUTS_KEPT:
            del cuts[next(iter(cuts))]

    def open_sessions(self) -> int:
        """The number of sockets tracked, for tests and the status."""
        return sum(len(held) for held in self._by_engine.values())

    @staticmethod
    def _cut(writers: Set[asyncio.StreamWriter], other: Dict[str, Set[asyncio.StreamWriter]]) -> None:
        """
        Abort sockets taken from one table, and drop them from the other.

        Args:
            writers: The sockets popped from one table.
            other: The other table, which still lists them.
        """
        _abort(writers)
        LoginLane._drop(writers, other)

    @staticmethod
    def _drop(writers: Set[asyncio.StreamWriter], table: Dict[str, Set[asyncio.StreamWriter]]) -> None:
        """
        Drop cut sockets from a table that still lists them, and any entry left empty.

        Args:
            writers: The sockets cut.
            table: A table that may still list them.
        """
        if not writers:
            return
        for key in list(table):
            table[key].difference_update(writers)
            if not table[key]:
                del table[key]


# =============================================================================
# HELPERS
# =============================================================================


def _abort(writers: Iterable[asyncio.StreamWriter]) -> None:
    """Close sockets at once, dropping what is unsent: a revoked session sends nothing more."""
    for writer in list(writers):
        transport = writer.transport
        if transport is not None and not transport.is_closing():
            transport.abort()


def _host_and_port(origin: str, protocol: str, name: str) -> Tuple[str, int]:
    """
    The host and port of a login connection's origin (``<protocol>://<host>:<port>``).

    Args:
        origin: The grant's origin, as identity built it from the connection's fields.
        protocol: The listener's protocol, which the origin must carry.
        name: The type's name, for a refusal.

    Returns:
        ``(host, port)``; an IPv6 host without its brackets.

    Raises:
        LoginRefused: ``bad_origin`` when the origin is not one.
    """
    parts = urlsplit(origin or '')
    try:
        port = parts.port
    except ValueError:
        port = None
    if parts.scheme != protocol or not parts.hostname or port is None:
        raise LoginRefused('bad_origin', f"The {name} connection's host and port are not a {protocol} address")
    return parts.hostname, port


def _hosts_and_ports(origin: str, protocol: str, name: str) -> List[Tuple[str, int]]:
    """
    The hosts and ports of a login connection's origin, in order: one, or a postgres host list's.

    Identity writes a host list as ``<protocol>://<host>:<port>,<host>:<port>``
    (``task_identity._login_origin``); each is read as one origin.

    Args:
        origin: The grant's origin.
        protocol: The listener's protocol, which the origin must carry.
        name: The type's name, for a refusal.

    Returns:
        ``[(host, port), ...]``, each IPv6 host without its brackets.

    Raises:
        LoginRefused: ``bad_origin`` when any of them is not one.
    """
    prefix = f'{protocol}://'
    if not isinstance(origin, str) or not origin.startswith(prefix):
        raise LoginRefused('bad_origin', f"The {name} connection's host and port are not a {protocol} address")
    return [_host_and_port(prefix + item, protocol, name) for item in origin[len(prefix) :].split(',')]


def client_cert_of(value_of: Callable[[str], Optional[str]]) -> Optional[ClientCert]:
    """
    A connection's client certificate (``sslcert``, ``sslkey``, ``sslpassword``), or None when it holds none.

    Args:
        value_of: A field's value by short name, secret or plain (``Grant.value``).

    Returns:
        The certificate; None when neither ``sslcert`` nor ``sslkey`` is set.

    Raises:
        LoginRefused: ``bad_sslcert`` when one is set without the other.
    """
    cert, key = value_of('sslcert') or '', value_of('sslkey') or ''
    if not cert.strip() and not key.strip():
        return None
    if not cert.strip() or not key.strip():
        raise LoginRefused('bad_sslcert', 'sslcert and sslkey are a client certificate and its key: both or neither')
    return ClientCert(cert, key, value_of('sslpassword') or '')


def client_cert_problem(cert: Any, key: Any, password: Any = '') -> Optional[str]:
    """
    What is wrong with a client certificate and its key, or None when they load together: the save-time check.

    The same load a login makes (:func:`load_client_cert`, its files removed
    on every path), into a context of its own that is then dropped.

    Args:
        cert: The ``sslcert`` field's value.
        key: The ``sslkey`` secret's value.
        password: The ``sslpassword`` secret's value; empty for an unencrypted key.

    Returns:
        A sentence naming the fields, never their text; None when they load.
    """
    if not all(isinstance(value, str) for value in (cert, key, password or '')):
        return 'sslcert, sslkey and sslpassword are text'
    if not cert.strip() or not key.strip():
        return 'sslcert and sslkey are a client certificate and its key: both or neither'
    return load_client_cert(_build_context('verify-full', OperatorRoots()), ClientCert(cert, key, password or ''))


def rootcert_problem(value: Any) -> Optional[str]:
    """
    What is wrong with a connection's root certificate (``sslrootcert``), or None when it loads.

    The one check, made when a connection is saved (so the form refuses a bad
    one) and again when a login builds its TLS context.

    Args:
        value: The field's value.

    Returns:
        A sentence naming the field, never its value; None for PEM text of at
        most :data:`MAX_ROOTCERT` bytes holding at least one certificate.
    """
    if not isinstance(value, str):
        return 'sslrootcert is the PEM text of one or more certificates'
    if len(value) > MAX_ROOTCERT:
        return f'sslrootcert is over {MAX_ROOTCERT // 1024} KB'
    # Text holding a non-ASCII character is refused by the loader with a TypeError
    try:
        ssl.create_default_context().load_verify_locations(cadata=value)
    except (ssl.SSLError, ValueError, TypeError):
        return 'sslrootcert is not the PEM text of a certificate'
    return None


def _option_words(text: str) -> List[str]:
    """
    A connection's options split into words as the server splits them: on spaces, ``\\`` escaping the next character.

    Args:
        text: The options, control characters already refused.

    Returns:
        The words, each with its escapes resolved.
    """
    words: List[str] = []
    word: List[str] = []
    escaped = False
    for char in text:
        if escaped:
            word.append(char)
            escaped = False
        elif char == '\\':
            escaped = True
        elif char == ' ':
            if word:
                words.append(''.join(word))
                word = []
        else:
            word.append(char)
    if escaped:
        word.append('\\')
    if word:
        words.append(''.join(word))
    return words


def options_problem(value: Any) -> Optional[str]:
    """
    What is wrong with a postgres connection's options (``options``, libpq's PGOPTIONS), or None when they are usable.

    The one check, made when a connection is saved (so the form refuses bad
    options) and again when a login sends them. Options set session settings
    only: each item is ``-c name=value`` (or ``-cname=value``) or
    ``--name=value``, separated by spaces, ``\\`` escaping a space in a value,
    as the server reads PGOPTIONS. Any other server switch is refused.
    Settings the database itself polices pass: ``role`` and
    ``session_authorization`` are the database's to grant or refuse, as with
    PGOPTIONS before. ``replication`` and a ``_pq_.`` protocol extension are
    StartupMessage parameters of their own, which no ``-c`` item can become
    (inside options they are GUC names, ``_pq_.x`` a custom one), so none is
    refused here.

    Args:
        value: The field's value; empty is none.

    Returns:
        A sentence naming the field, never its value; None for usable options.
    """
    if not isinstance(value, str):
        return 'options is text'
    if len(value.encode('utf-8')) > MAX_OPTIONS:
        return f'options is over {MAX_OPTIONS} bytes'
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        return 'options holds a control character'
    words = _option_words(value)
    index = 0
    while index < len(words):
        word = words[index]
        if word == '-c':
            index += 1
            if index == len(words):
                return 'options ends with -c and no setting'
            setting = words[index]
        elif word.startswith('-c'):
            setting = word[2:]
        elif word.startswith('--'):
            setting = word[2:]
        else:
            return 'options holds an item that is not -c name=value or --name=value'
        name, equals, _ = setting.partition('=')
        if not equals or not _OPTION_NAME.fullmatch(name):
            return 'options holds a setting that is not name=value, its name letters, digits, _ and .'
        index += 1
    return None


def buffered(reader: asyncio.StreamReader) -> int:
    """
    The bytes a stream has read and not yet handed out.

    Before a STARTTLS upgrade (``start_tls``) this must be 0: asyncio keeps
    the reader's buffer across the upgrade, so a byte read before it would be
    handed out afterwards as if TLS had protected it (an on-path attacker
    appending a plaintext answer, CVE-2021-23222's class). There is no public
    way to see the buffer, so this reads asyncio's own.

    Args:
        reader: The stream about to be upgraded.

    Returns:
        The number of buffered bytes.
    """
    return len(getattr(reader, '_buffer', b''))


def is_loopback(peer: Optional[str]) -> bool:
    """
    Whether a connection comes from this machine (IPv4, IPv6 or IPv4-mapped loopback).

    A login proves its engine through identity, which checks this itself; a
    request that proves nothing (a Postgres cancel) is served from here only.

    Args:
        peer: The connection's address, or None when the listener could not tell.

    Returns:
        True for a loopback address.
    """
    if not peer:
        return False
    try:
        address = ipaddress.ip_address(peer)
    except ValueError:
        return False
    mapped = getattr(address, 'ipv4_mapped', None)
    return (mapped or address).is_loopback


def is_ip_literal(host: str) -> bool:
    """True when a host is an IP address, not a name (a certificate names it in an IP SAN)."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def host_order(upstream: Upstream) -> Iterator[Tuple[str, Upstream]]:
    """
    A host list's tries in libpq's order: each pass's server kind, then each host in order.

    The one order every walk of a host list follows (the postgres
    terminator's login, a connection's Test): the hosts as written, once per
    pass; prefer-standby makes two passes, a standby first, then any server.
    Whether a failure moves on to the next try is the protocol's to say
    (``postgres.try_next_host``).

    Args:
        upstream: A login's upstream: its first host, its others in
            ``alternates``, and its ``target_session_attrs``.

    Yields:
        ``(wanted, host)``: the server kind this try asks for (``any``,
        ``read-write``, ``read-only``, ``primary`` or ``standby``) and the
        host's own upstream.
    """
    candidates = (upstream, *upstream.alternates)
    attrs = upstream.target_session_attrs
    passes = ('standby', 'any') if attrs == 'prefer-standby' else (attrs,)
    for wanted in passes:
        for candidate in candidates:
            yield wanted, candidate


__all__: List[str] = [
    'CONNECT_TIMEOUT',
    'MAX_DERIVATIONS',
    'MAX_ENGINE_LOGINS',
    'MAX_ENGINE_WAITERS',
    'MAX_PENDING_LOGINS',
    'MAX_CLIENT_KEY',
    'MAX_OPTIONS',
    'MAX_ROOTCERT',
    'NO_TLS',
    'NO_TLS_FOR_CLIENT_CERT',
    'PRE_PROOF_TIMEOUT',
    'LOGIN_TIERS',
    'LOGIN_TIER_REFUSAL',
    'READ_SCOPE',
    'SERVED_PROTOCOLS',
    'SSLMODES',
    'TARGET_SESSION_ATTRS',
    'WRITE_SCOPE',
    'LoginLane',
    'LoginRefused',
    'ClientCert',
    'TlsPolicy',
    'Upstream',
    'buffered',
    'client_cert_of',
    'client_cert_problem',
    'host_order',
    'is_ip_literal',
    'load_client_cert',
    'load_client_certs',
    'options_problem',
    'rootcert_problem',
    'is_loopback',
    'login_budget',
]
