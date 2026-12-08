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
A database login's client side: the upstream it names, its TLS policy, and the checks on a connection's login fields.

The database doors' PostgreSQL gate logs in to a customer's database with
these (:mod:`.postgres` holds the protocol's client half). The credentials
commands check a login connection's form with :func:`client_cert_problem`,
:func:`options_problem` and :func:`rootcert_problem`, and a run's start reads
the login tiers (:data:`LOGIN_TIERS`).

Nothing here logs or raises a password: a :class:`LoginRefused` carries a
stable code and a message safe to show.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import re
import ssl
import tempfile
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple, Union

from ..trust import OperatorRoots, verified_context

#: An address an upstream host resolved to
IPAddress = Union[ipaddress.IPv4Address, ipaddress.IPv6Address]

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
    'MAX_CLIENT_KEY',
    'MAX_OPTIONS',
    'MAX_ROOTCERT',
    'NO_TLS',
    'NO_TLS_FOR_CLIENT_CERT',
    'LOGIN_TIERS',
    'LOGIN_TIER_REFUSAL',
    'READ_SCOPE',
    'SSLMODES',
    'TARGET_SESSION_ATTRS',
    'WRITE_SCOPE',
    'LoginRefused',
    'ClientCert',
    'TlsPolicy',
    'Upstream',
    'buffered',
    'client_cert_problem',
    'host_order',
    'load_client_cert',
    'load_client_certs',
    'options_problem',
    'rootcert_problem',
]
