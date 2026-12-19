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
Checks on a database-login connection's fields, the sslmode its TLS takes, and its login tiers.

The credentials commands check a login connection's form with
:func:`client_cert_problem` (its client certificate and key load together)
and :func:`options_problem` (a postgres connection's options set session
settings only). The credential call reads the sslmode a host's TLS takes on
the hosted server (:meth:`TlsPolicy.mode_for`), and a connection's scopes are
read against the login tiers (:data:`LOGIN_TIERS`).

Nothing here logs or returns a password or a key: a check answers with a
sentence naming the fields, and a :class:`LoginRefused` carries a stable code
and a message safe to show.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import ssl
import tempfile
from dataclasses import dataclass, field
from typing import Any, Iterable, List, Optional, Sequence, Union

from ai.common.utils.outbound import MAX_CONNECTION_CA

from ..trust import OperatorRoots, verified_context

#: An address a database host resolved to
IPAddress = Union[ipaddress.IPv4Address, ipaddress.IPv6Address]

#: libpq's sslmode values, the credential's ``sslmode`` field (default ``prefer``)
SSLMODES = ('disable', 'allow', 'prefer', 'require', 'verify-ca', 'verify-full')

#: The tier names a login type's scopes take
READ_SCOPE = 'read'
WRITE_SCOPE = 'write'

#: The tiers, which share a login connection's scopes list with the databases it allows
LOGIN_TIERS = (READ_SCOPE, WRITE_SCOPE)

#: Why no database named as a tier is granted: it would grant that tier too
LOGIN_TIER_REFUSAL = (
    "read and write are the tier names; a database with that name can't be granted through a login connection"
)

#: The largest client certificate chain a connection may carry (PEM text): a connection CA field's limit
MAX_ROOTCERT = MAX_CONNECTION_CA

#: The largest client key a connection may carry (PEM text, a secret field): RSA-4096 is about 3.3 KB, and
#: the whole sealed secret must fit every keyring (the hosted one keeps 49,120 bytes, the OSS file 65,536)
MAX_CLIENT_KEY = 32 * 1024

_log = logging.getLogger(__name__)

#: The longest options a postgres connection may carry (``options``, libpq's PGOPTIONS), in bytes
MAX_OPTIONS = 1024

#: A setting's name in a connection's options: a GUC's, a custom one's (``app.mode``) included
_OPTION_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_.]*')

# =============================================================================
# REFUSALS
# =============================================================================


class LoginRefused(Exception):
    """
    A login connection's field that is refused, with a stable code and a message safe to show.

    Attributes:
        code: The refusal's code (``bad_sslmode``).
        message: What the caller is told. Never a password or a key.
    """

    def __init__(self, code: str, message: str) -> None:
        """
        Build a refusal.

        Args:
            code: The refusal's code.
            message: What the caller is told.
        """
        super().__init__(f'{code}: {message}')
        self.code = code
        self.message = message


# =============================================================================
# TLS
# =============================================================================


class TlsPolicy:
    """The TLS rule for a database login's hosts: the sslmode a host's TLS takes (:meth:`mode_for`)."""

    @staticmethod
    def mode_for(
        addresses: Iterable[IPAddress],
        sslmode: Optional[str],
        hosted: bool,
        rootcert: Optional[str] = None,
        client: Optional['ClientCert'] = None,
    ) -> str:
        """
        The sslmode one host's TLS takes.

        On a hosted server, a host with any public address is ``verify-full``,
        whatever the connection says: plaintext to a public host is refused.
        Otherwise (a private host, or any host on OSS) the connection's
        ``sslmode`` holds, ``prefer`` when it names none. A root certificate
        given with ``require`` means the CA is checked (``verify-ca``), as libpq
        reads it.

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


# =============================================================================
# A CLIENT CERTIFICATE
# =============================================================================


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
    Load a client certificate and its key into one context (:func:`load_client_certs` for one context).

    Args:
        context: A context of its own (never a shared one).
        client: The certificate, the key and its password.

    Returns:
        None when both loaded; else a sentence naming the fields, never their text.
    """
    return load_client_certs((context,), client)


def load_client_certs(contexts: Sequence[ssl.SSLContext], client: ClientCert) -> Optional[str]:
    """
    Load a client certificate and its key into contexts, through files written once that exist only while they load.

    Python's ``ssl`` module loads a certificate chain and a private key from
    files only: ``SSLContext.load_cert_chain`` takes paths, and the standard
    library (the dist's CPython 3.12) has no in-memory form for them
    (``cadata`` exists for trusted roots alone). So the two are written ONCE
    to a directory made for this one load (``mkdtemp``: owner-only on POSIX,
    in the user's own temp folder on Windows), each file created exclusively
    with owner-only mode, the key exactly as given (an encrypted key stays
    encrypted on disk; its password goes to the loader, never a decrypted
    copy), and loaded into each of the contexts. Both files and the directory
    are removed in a ``finally``, on every path: a load that fails, and one
    interrupted. Each removal is its own: a file that will not go never keeps
    the other on disk, and a failure is logged naming the path, never what it
    held. The password is passed as a callable, so OpenSSL never prompts on
    a console for an encrypted key given none. Temporary storage that
    refuses the files (no space, no permission) is a refusal too, never an
    error escaping the check: whatever was written is still removed.

    This blocks (files, and the key's decryption): call it off any event
    loop.

    Args:
        contexts: Contexts of their own (never a shared one).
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
        directory: The directory made for one load.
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
# THE FORM'S CHECKS
# =============================================================================


def client_cert_problem(cert: Any, key: Any, password: Any = '') -> Optional[str]:
    """
    What is wrong with a client certificate and its key, or None when they load together: the save-time check.

    A real load (:func:`load_client_cert`, its files removed on every path),
    into a context of its own that is then dropped.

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

    The check made when a connection is saved, so the form refuses bad
    options. Options set session settings only: each item is
    ``-c name=value`` (or ``-cname=value``) or ``--name=value``, separated by
    spaces, ``\\`` escaping a space in a value, as the server reads
    PGOPTIONS. Any other server switch is refused. Settings the database
    itself polices pass: ``role`` and ``session_authorization`` are the
    database's to grant or refuse, as with PGOPTIONS before. ``replication``
    and a ``_pq_.`` protocol extension are StartupMessage parameters of their
    own, which no ``-c`` item can become (inside options they are GUC names,
    ``_pq_.x`` a custom one), so none is refused here.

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


__all__: List[str] = [
    'MAX_CLIENT_KEY',
    'MAX_OPTIONS',
    'MAX_ROOTCERT',
    'LOGIN_TIERS',
    'LOGIN_TIER_REFUSAL',
    'READ_SCOPE',
    'SSLMODES',
    'WRITE_SCOPE',
    'LoginRefused',
    'ClientCert',
    'TlsPolicy',
    'client_cert_problem',
    'load_client_cert',
    'load_client_certs',
    'options_problem',
]
