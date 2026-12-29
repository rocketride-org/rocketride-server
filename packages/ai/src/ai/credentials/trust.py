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
What a database login trusts when it reaches a customer's database over TLS.

The base context (:func:`verified_context`) holds the system store, loaded
where the system installs it (OpenSSL's built-in default paths, and on
Windows its CA and ROOT stores), never where ``SSL_CERT_FILE`` or
``SSL_CERT_DIR`` point OpenSSL instead, so an environment naming one
corporate CA never removes the public roots. Beside them, the operator's
CA certificates: the one outbound setting, ``RR_OUTBOUND_CA_FILE``, read as
every outbound client of the server reads it
(``ai.common.utils.outbound.read_settings``: CERTIFICATE blocks only, no
private key, at most 256 KiB, each one loading). No other variable adds to
the gate's trust. A certificate is only ever added, so nothing that
verified without the setting stops verifying.

The setting is read once (:func:`operator_roots`), its certificates kept in
memory. A file the setting cannot use stops the start, in the setting's
own words.
"""

from __future__ import annotations

import functools
import hashlib
import logging
import os
import re
import ssl
import sys
from dataclasses import dataclass, field
from typing import Mapping, Optional, Tuple


_log = logging.getLogger(__name__)


#: One PEM certificate in a bundle's text.
_PEM_CERTIFICATE = re.compile(r'-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\s]+?-----END CERTIFICATE-----')


class OperatorBundleError(Exception):
    """The operator's CA setting (``RR_OUTBOUND_CA_FILE``) names a file it cannot use: the service does not start."""


@dataclass(frozen=True)
class OperatorRoots:
    """
    The operator's CA bundles, as read at the service's start.

    Attributes:
        files: PEM files, in the order read, each once.
        directories: Directories of certificates (OpenSSL's ``capath``), each once.
        pem: Their certificates, read once when this is built (at the
            service's start): what every context is given, so none reads
            the disk again.
    """

    files: Tuple[str, ...] = ()
    directories: Tuple[str, ...] = ()
    pem: str = field(default='', compare=False, repr=False)

    def __post_init__(self) -> None:
        """Read the bundles' certificates once, each certificate once (by its DER's SHA-256), unless given them."""
        if not self.pem and (self.files or self.directories):
            found = [*(_certificates(path) for path in self.files), *(_certificates(path) for path in self.directories)]
            object.__setattr__(self, 'pem', _unique('\n'.join(found)))

    def add_to(self, context: ssl.SSLContext) -> None:
        """
        Trust these beside whatever the context trusts already: a root is only added, never removed.

        From the certificates read at the start, never the disk: a bundle
        rotated or removed since changes nothing until the next start.

        Args:
            context: The context.
        """
        if self.pem:
            context.load_verify_locations(cadata=self.pem)


def _unique(text: str) -> str:
    """
    The PEM certificates in ``text``, each once (by its DER's SHA-256), in the order first met.

    A directory of hashed certificates (SSL_CERT_DIR=/etc/ssl/certs) holds each
    under its name and its hash: every context loads the result, so each is
    parsed there once.
    """
    seen: set = set()
    unique = []
    for block in _PEM_CERTIFICATE.findall(text):
        try:
            fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(block)).digest()
        except ValueError:
            continue
        if fingerprint not in seen:
            seen.add(fingerprint)
            unique.append(block)
    return '\n'.join(unique)


def _certificates(path: str) -> str:
    """
    The PEM certificates a bundle holds: a file's, or every file's in a directory; ``''`` for none.

    Args:
        path: A PEM file or a directory of them.

    Returns:
        The certificates' PEM text, one after another.
    """
    names = sorted(os.path.join(path, name) for name in os.listdir(path)) if os.path.isdir(path) else [path]
    found = []
    for name in names:
        if not os.path.isfile(name):
            continue
        try:
            with open(name, encoding='ascii', errors='ignore') as handle:
                found.extend(_PEM_CERTIFICATE.findall(handle.read(_MAX_BUNDLE)))
        except OSError:
            continue
    return '\n'.join(found)


#: The most of one bundle file read: far beyond any CA bundle (certifi's is about 300 KB).
_MAX_BUNDLE = 16 * 1024 * 1024


def operator_roots(environ: Optional[Mapping[str, str]] = None) -> OperatorRoots:
    """
    The operator's CA certificates for the database doors: ``RR_OUTBOUND_CA_FILE``'s, as the outbound setting reads them.

    The same reader, check and limit as every outbound client of the server
    (``ai.common.utils.outbound.read_settings``), so the gate trusts exactly
    what the rest of the server does. ``RR_EGRESS_CA_BUNDLE``,
    ``SSL_CERT_FILE``, ``SSL_CERT_DIR``, ``REQUESTS_CA_BUNDLE``,
    ``CURL_CA_BUNDLE``, ``AWS_CA_BUNDLE`` and
    ``GRPC_DEFAULT_SSL_ROOTS_FILE_PATH`` are not read: their certificates
    belong in that file.

    Args:
        environ: The environment to read; the process's when None.

    Returns:
        The file's certificates, each once; none when the setting names no file.

    Raises:
        OperatorBundleError: The outbound setting is one the server cannot
            use (a file that cannot be read, holds a private key, holds no
            certificate, is over the limit, or does not load), in its own
            words.
    """
    # Deferred: the outbound module is the server's, read here only at the service's start
    from ai.common.utils.outbound import CA_FILE_VARIABLE, OutboundSettingError, read_settings

    environ = os.environ if environ is None else environ
    try:
        setting = read_settings(environ)
    except OutboundSettingError as error:
        raise OperatorBundleError(f'{error}: the server does not start') from None
    if setting is None or not setting.ca_pem:
        return OperatorRoots()
    return OperatorRoots((str(environ.get(CA_FILE_VARIABLE, '')).strip(),), (), pem=_unique(setting.ca_pem))


#: The CA variables whose certificates the database doors added to their trust before ``RR_OUTBOUND_CA_FILE`` became
#: their only one. None is read by the doors now.
RETIRED_CA_VARIABLES: Tuple[str, ...] = (
    'RR_EGRESS_CA_BUNDLE',
    'SSL_CERT_FILE',
    'SSL_CERT_DIR',
    'REQUESTS_CA_BUNDLE',
    'CURL_CA_BUNDLE',
    'AWS_CA_BUNDLE',
    'GRPC_DEFAULT_SSL_ROOTS_FILE_PATH',
)


def _same_path(first: str, second: str) -> bool:
    """Whether two paths name the same place once links are followed (case-blind where the platform is)."""
    return os.path.normcase(os.path.realpath(first)) == os.path.normcase(os.path.realpath(second))


def _names_the_openssl_default(name: str, value: str) -> bool:
    """
    Whether ``SSL_CERT_FILE`` or ``SSL_CERT_DIR`` names OpenSSL's own default file or directory.

    A container commonly sets them so, and the setting carries no private CA,
    so it is not warned of. Every directory ``SSL_CERT_DIR`` lists must be the
    default for it to count.
    """
    defaults = ssl.get_default_verify_paths()
    if name == 'SSL_CERT_FILE':
        return bool(defaults.openssl_cafile) and _same_path(value, defaults.openssl_cafile)
    if name == 'SSL_CERT_DIR':
        entries = [entry.strip() for entry in value.split(os.pathsep) if entry.strip()]
        return (
            bool(entries)
            and bool(defaults.openssl_capath)
            and all(_same_path(entry, defaults.openssl_capath) for entry in entries)
        )
    return False


def warn_retired_ca_variables(environ: Optional[Mapping[str, str]] = None) -> Tuple[str, ...]:
    """
    Warn once at the start, in one line, naming every CA variable the environment sets that the doors no longer add.

    A private CA that reached a database through one of these used to be
    trusted; now the server starts normally and the connection fails on its
    certificate. This names each such variable at the start, whether or not
    ``RR_OUTBOUND_CA_FILE`` is set too (an operator may expect the old
    variable to add to it). ``SSL_CERT_FILE`` and ``SSL_CERT_DIR`` naming
    OpenSSL's own default are left out. The line says what changed and that
    the variables still serve the clients that read them: an install whose
    other clients need one (a server's own HTTPS calls, say) keeps it set. It
    names the variables only, never a value or what one points at, and the
    start goes on.

    Args:
        environ: The environment to read; the process's when None.

    Returns:
        The variables warned of, in :data:`RETIRED_CA_VARIABLES`' order.
    """
    # Deferred, as in operator_roots: the outbound module is the server's
    from ai.common.utils.outbound import CA_FILE_VARIABLE

    environ = os.environ if environ is None else environ
    named = []
    for name in RETIRED_CA_VARIABLES:
        value = str(environ.get(name, '')).strip()
        if value and not _names_the_openssl_default(name, value):
            named.append(name)
    if named:
        one = len(named) == 1
        listed = named[0] if one else f'{", ".join(named[:-1])} and {named[-1]}'
        _log.warning(
            '%s %s set; the database doors no longer add %s certificates to their trust.'
            ' A database whose certificate is checked against a private CA needs that CA in the file %s names.'
            ' %s still %s the clients that read %s.',
            listed,
            'is' if one else 'are',
            'its' if one else 'their',
            CA_FILE_VARIABLE,
            listed,
            'serves' if one else 'serve',
            'it' if one else 'them',
        )
    return tuple(named)


def system_roots(context: ssl.SSLContext) -> None:
    """
    Load the system's trusted roots where the system installs them, whatever the environment says.

    ``ssl.create_default_context`` loads OpenSSL's default paths, which
    ``SSL_CERT_FILE`` and ``SSL_CERT_DIR`` REPLACE on Linux and macOS: one
    naming a corporate CA alone left a context with no public root. Here the
    paths OpenSSL was built with (``openssl_cafile``, ``openssl_capath``) are
    loaded, never the environment's, and on Windows the CA and ROOT stores, as
    CPython reads them for server authentication. The operator's certificates
    (``RR_OUTBOUND_CA_FILE``, :func:`operator_roots`) are added beside these.

    Args:
        context: The context to load them into.
    """
    paths = ssl.get_default_verify_paths()
    if paths.openssl_cafile and os.path.isfile(paths.openssl_cafile):
        context.load_verify_locations(cafile=paths.openssl_cafile)
    if paths.openssl_capath and os.path.isdir(paths.openssl_capath):
        context.load_verify_locations(capath=paths.openssl_capath)
    if sys.platform == 'win32':
        for store in ('CA', 'ROOT'):
            certificates = bytearray()
            for certificate, encoding, trust in ssl.enum_certificates(store):
                if encoding == 'x509_asn' and (trust is True or ssl.Purpose.SERVER_AUTH.oid in trust):
                    certificates.extend(certificate)
            if certificates:
                context.load_verify_locations(cadata=bytes(certificates))


def system_roots_pem() -> str:
    """
    The system's trusted roots as PEM text, for a client that takes a file (libpq): never the environment's either.

    Returns:
        The text; ``''`` when the system installs none.
    """
    from ai.common.utils import outbound

    if sys.platform == 'win32':
        return outbound._system_roots_pem()
    paths = ssl.get_default_verify_paths()
    return outbound._store_roots_pem(paths.openssl_cafile, paths.openssl_capath)


@functools.lru_cache(maxsize=1)
def default_verify_flags() -> ssl.VerifyFlags:
    """
    The verification flags ``ssl.create_default_context`` gives a client context on the Python running this.

    Read from the factory's own context, once, so whatever a version sets is
    kept (as ``client._new_shared_context`` keeps it); only the flags are
    taken, never the roots that context loaded from the environment.

    Returns:
        The flags.
    """
    return ssl.create_default_context(ssl.Purpose.SERVER_AUTH).verify_flags


def verified_context(roots: OperatorRoots) -> ssl.SSLContext:
    """
    The base of every context but the HTTP relay's: the system's roots, the operator's beside them, the certificate and its name checked.

    The gRPC relay's (:func:`grpc_context`) and the login lane's
    (``login.lane``, which loosens it per sslmode) start here, so both trust
    what the operator's bundle adds, and neither loses the system's roots to
    an environment variable (:func:`system_roots`).

    Args:
        roots: The operator's bundles.

    Returns:
        A new context.
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    # The runtime's default verification, as ssl.create_default_context sets it
    # (Python 3.13 adds VERIFY_X509_STRICT and VERIFY_X509_PARTIAL_CHAIN);
    # its roots are never taken from there (system_roots, below)
    context.verify_flags = default_verify_flags()
    system_roots(context)
    roots.add_to(context)
    return context
