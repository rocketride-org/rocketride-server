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
What the egress proxy's relays trust when they reach a provider over TLS (O7, R365).

Every TLS context a relay uses toward a provider is built here, so none can
miss a root:

- the relay's usual roots, as before R365: certifi's bundle for the HTTP
  relay (as httpx gives it, the environment never read); the system store for
  the gRPC relay and the login lane (:func:`verified_context`), loaded where
  the system installs it (OpenSSL's built-in default paths, and on Windows
  its CA and ROOT stores), never where ``SSL_CERT_FILE`` or ``SSL_CERT_DIR``
  point OpenSSL instead: those are bundles of the operator's, added beside
  it, so one holding a corporate CA alone never removes the public roots;
- beside them, the operator's own bundle: a deployment behind a private CA
  sets it once for every connection. Its documented name is
  :data:`OPERATOR_BUNDLE`; the names the libraries the nodes used before their
  conversion read are honoured too (:data:`LEGACY_BUNDLES`), so a deployment
  that set one of them keeps working with no change. Each relay trusts all of
  them at once: a bundle is only ever added, so nothing that verified without
  one stops verifying;
- beside those, a connection's own CA (its type's ``tls.ca`` field), on that
  connection's requests only.

The bundles are read once, at the service's start (:func:`operator_roots`),
their certificates kept in memory and added to each context from there: a file
rotated or removed later changes nothing until the next start, and no request
fails for it. A path in :data:`OPERATOR_BUNDLE` that does not load (a file or a
directory holding no certificate) stops the start, naming the variable and the path; one in a legacy name is logged as an error and left
out, since a stale variable a deployment never relied on (an
``AWS_CA_BUNDLE`` where no S3 is used) did nothing before either.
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
from typing import Mapping, Optional, Sequence, Tuple

import httpx

_log = logging.getLogger(__name__)

#: The operator's CA bundle for the egress proxy: a PEM file, or a directory of hashed certificates.
OPERATOR_BUNDLE = 'RR_EGRESS_CA_BUNDLE'

#: The names the nodes' libraries read before their conversion, read too: OpenSSL's and httpx's
#: (SSL_CERT_FILE, SSL_CERT_DIR), requests' (REQUESTS_CA_BUNDLE, CURL_CA_BUNDLE), botocore's
#: (AWS_CA_BUNDLE) and grpcio's (GRPC_DEFAULT_SSL_ROOTS_FILE_PATH).
LEGACY_BUNDLES = (
    'SSL_CERT_FILE',
    'SSL_CERT_DIR',
    'REQUESTS_CA_BUNDLE',
    'CURL_CA_BUNDLE',
    'AWS_CA_BUNDLE',
    'GRPC_DEFAULT_SSL_ROOTS_FILE_PATH',
)

#: The names whose value may list several directories, as OpenSSL reads SSL_CERT_DIR:
#: separated by ``os.pathsep`` (``:``, or ``;`` on Windows). Every other name is one path.
_PATH_LISTS = frozenset({'SSL_CERT_DIR'})


#: One PEM certificate in a bundle's text.
_PEM_CERTIFICATE = re.compile(r'-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\s]+?-----END CERTIFICATE-----')


class OperatorBundleError(Exception):
    """The operator's bundle (:data:`OPERATOR_BUNDLE`) names a path that does not load: the service does not start."""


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


def _load(path: str) -> Tuple[Optional[str], str]:
    """
    A bundle's certificates, read once and checked as read: a file or a directory alike.

    Returns:
        ``(problem, pem)``: why the path cannot be trusted, as a phrase, and
        ``''``; or None and the certificates' PEM text, the very text checked,
        which is what the relays trust (never a second read, which a file
        replaced in between would make another).
    """
    if not os.path.isdir(path) and not os.path.isfile(path):
        return 'does not exist', ''
    try:
        pem = _certificates(path)
        if not pem:
            raise ValueError('no certificate')
        ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=pem)
    except (ssl.SSLError, OSError, ValueError):
        return 'holds no certificate the proxy can load', ''
    return None, pem


def operator_roots(environ: Optional[Mapping[str, str]] = None) -> OperatorRoots:
    """
    The operator's CA bundles from the environment: :data:`OPERATOR_BUNDLE` and every :data:`LEGACY_BUNDLES` name set.

    ``SSL_CERT_DIR`` may list several directories, as OpenSSL reads it
    (:data:`_PATH_LISTS`); each is judged on its own.

    Args:
        environ: The environment to read; the process's when None.

    Returns:
        The bundles that load.

    Raises:
        OperatorBundleError: :data:`OPERATOR_BUNDLE` names a path that does
            not load. A legacy name that does is logged as an error, naming
            the variable and the path, and left out.
    """
    environ = os.environ if environ is None else environ
    files: list = []
    directories: list = []
    # Each path's certificates as read and checked, once: the roots hold these,
    # so a bundle replaced after its check (by one holding no certificate)
    # cannot slip an empty snapshot past it
    pems: dict = {}
    for name in (OPERATOR_BUNDLE, *LEGACY_BUNDLES):
        value = (environ.get(name) or '').strip()
        paths = value.split(os.pathsep) if name in _PATH_LISTS else [value]
        for path in (path.strip() for path in paths):
            if not path:
                continue
            problem, pem = _load(path)
            if problem is not None:
                if name == OPERATOR_BUNDLE:
                    raise OperatorBundleError(f'{name} names {path}, which {problem}: the egress proxy does not start')
                _log.error('%s names %s, which %s: the egress proxy does not trust it', name, path, problem)
                continue
            found = directories if os.path.isdir(path) else files
            if path not in found:
                found.append(path)
                pems[path] = pem
    # in the order OperatorRoots would read them: the files, then the directories
    pem = _unique('\n'.join(pems[path] for path in (*files, *directories)))
    return OperatorRoots(tuple(files), tuple(directories), pem=pem)


def http_context(roots: OperatorRoots, ca_pem: str = '', verify: bool = True) -> ssl.SSLContext:
    """
    A TLS context for the HTTP relay's upstream: certifi's roots, the operator's beside them, and a connection's CA.

    httpcore sets its ALPN on the context each time it connects, so each
    client gets a context of its own (an HTTP/2 and an HTTP/1.1 client never share one).

    Args:
        roots: The operator's bundles.
        ca_pem: A connection's own CA, PEM text; ``''`` for none.
        verify: False only for a connection that turned the check off (a
            signing type, O7): then nothing is trusted or checked.

    Returns:
        The context.
    """
    context = httpx.create_ssl_context(verify=verify, trust_env=False)
    if verify:
        roots.add_to(context)
        if ca_pem:
            context.load_verify_locations(cadata=ca_pem)
    return context


def system_roots(context: ssl.SSLContext) -> None:
    """
    Load the system's trusted roots where the system installs them, whatever the environment says.

    ``ssl.create_default_context`` loads OpenSSL's default paths, which
    ``SSL_CERT_FILE`` and ``SSL_CERT_DIR`` REPLACE on Linux and macOS: one
    naming a corporate CA alone left a context with no public root (Egres's
    review of R365, item 4). Here the paths OpenSSL was built with
    (``openssl_cafile``, ``openssl_capath``) are loaded, never the
    environment's, and on Windows the CA and ROOT stores, as CPython reads
    them for server authentication. The environment's bundles are the
    operator's (:data:`LEGACY_BUNDLES`), added beside these.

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


def grpc_context(
    roots: OperatorRoots, ca_pem: str = '', ca_file: Optional[str] = None, alpn: Sequence[str] = ('h2',)
) -> ssl.SSLContext:
    """
    A TLS context for the gRPC relay's upstream: the system's roots, the operator's beside them, and a connection's CA.

    Args:
        roots: The operator's bundles.
        ca_pem: A connection's own CA, PEM text; ``''`` for none.
        ca_file: An extra CA file (a test's provider), or None.
        alpn: The protocols offered: ``h2`` only, as gRPC speaks.

    Returns:
        The context.
    """
    context = verified_context(roots)
    if ca_file:
        context.load_verify_locations(cafile=ca_file)
    if ca_pem:
        context.load_verify_locations(cadata=ca_pem)
    context.set_alpn_protocols(list(alpn))
    return context
