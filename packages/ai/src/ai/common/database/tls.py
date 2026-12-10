# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The libpq settings a PostgreSQL connection's TLS fields ask for.

A connection holds a root certificate, a client certificate and its key as
PEM text, while libpq reads each from a file. So the text is written to a
file only the engine's own user can read, and the file's path is what libpq
is given. The caller owns the files it writes and removes them when its
IGlobal ends.

Every node that logs in to PostgreSQL on a connection reads its TLS fields
the same way, so they are read here once: ``db_postgres`` for its engine and
``store_postgres`` for its stores' sessions. ``pem_file`` also writes the CA
certificate of a vector store's connection whose client reads one from a file.
"""

import os
import sys
import tempfile

from typing import Any, Callable, Dict, Mapping

__all__ = ['pem_file', 'libpq_hosts', 'libpq_connect_args', 'NO_FILE']

#: The name of the file a connection that names no certificate, key or revocation list is pointed at.
_NO_FILE_NAME = 'rocketride-the-connection-names-none.pem'


def _no_file() -> str:
    """
    A path for a certificate, key or revocation list the connection does not name: one that is never there.

    libpq reads ``PGSSLROOTCERT``, ``PGSSLCERT``, ``PGSSLKEY`` and
    ``PGSSLCRL`` for a keyword it was not given, and falls back to the engine
    user's own ``~/.postgresql`` files after that. Both are the engine's, not
    the caller's, so each keyword is given a path instead: a name inside the
    engine's own installed directory, which only an installer writes and
    where this name is never created. Not a world-writable directory, where
    anything on the host could put a certificate there.

    A file that is not there leaves libpq without a client certificate and
    without a revocation list, which is what a connection naming none asks
    for; only a verifying mode with no root certificate fails, and it names
    the file, which is the connection's to fix.

    Returns:
        The path.
    """
    directory = os.path.dirname(sys.executable) or os.path.dirname(os.path.abspath(__file__))
    return os.path.join(directory, _NO_FILE_NAME)


#: Where a keyword whose file the connection does not hold points, instead of nowhere (see :func:`_no_file`).
NO_FILE = _no_file()


def pem_file(pem: str, prefix: str = 'rr-pg-') -> str:
    """
    Write a certificate or key a connection holds to a file for a driver (libpq, or a store's client) to read.

    The file is made by ``mkstemp``, which creates it readable and writable
    by the engine's own user alone. A file whose write fails is removed.

    Args:
        pem: The PEM text.
        prefix: The file name's prefix, so a node's files are its own to recognise.

    Returns:
        The file's path. Its caller removes it when the IGlobal that asked for it ends.
    """
    handle, path = tempfile.mkstemp(prefix=prefix, suffix='.pem')
    try:
        with os.fdopen(handle, 'w', encoding='utf-8') as out:
            out.write(pem)
    except BaseException:
        os.remove(path)
        raise
    return path


def _libpq_version() -> int:
    """
    The version of the libpq psycopg2 links, as PostgreSQL numbers one, or 0 where there is no psycopg2.

    Returns:
        The version number (160000 for libpq 16.0), so a keyword is passed
        only to a libpq that takes it: an older one refuses the whole
        connection string over one keyword it does not know.
    """
    try:
        import psycopg2
    except ImportError:
        return 0
    return int(getattr(psycopg2, '__libpq_version__', 0) or 0)


def _libpq_reads_system_roots() -> bool:
    """
    Whether the libpq psycopg2 links reads the system's trust roots for ``sslrootcert='system'``.

    libpq 16 is the first that does; without psycopg2, or with an older libpq, the answer is no.
    """
    return _libpq_version() >= 160000


def _libpq_takes_sslcertmode() -> bool:
    """Whether the libpq psycopg2 links takes ``sslcertmode``, which says outright that no client certificate goes."""
    return _libpq_version() >= 160000


def libpq_hosts(host: str, port: Any) -> Dict[str, str]:
    """
    A connection's host field as libpq takes it: its hosts in one list, their ports in another.

    The field holds up to eight hosts, comma-separated, each with its own
    ``:port`` where it differs from the connection's Port, and an IPv6
    address in brackets. libpq reads a port only from its own ``port``
    keyword, which takes a list of the same length, so a host carrying one is
    split here; without this, ``db2.example.com:5433`` is looked up as a host
    name and the connection fails.

    Args:
        host: The connection's ``host`` field.
        port: The connection's ``port`` field, used for every host naming none.

    Returns:
        ``{'host': ..., 'port': ...}``, both comma-separated, for psycopg2 or
        a SQLAlchemy URL's query.
    """
    hosts, ports = [], []
    for entry in str(host or '').split(','):
        entry = entry.strip()
        if not entry:
            continue
        if entry.startswith('['):
            # An IPv6 address, bracketed so its own colons are not read as a port
            address, _, rest = entry.partition(']')
            name, own = address[1:], rest.lstrip(':')
        elif entry.count(':') == 1:
            name, _, own = entry.partition(':')
        else:
            name, own = entry, ''
        hosts.append(name)
        ports.append(own or str(port or ''))
    return {'host': ','.join(hosts), 'port': ','.join(ports)}


def _root_certificates(fields: Mapping[str, Any], mode: str) -> str:
    """
    The text libpq reads as its root certificate file, or '' for none.

    libpq trusts that file INSTEAD of any other roots (what ``sslrootcert``
    means), so a connection that names a root certificate is pinned to it.
    It stays pinned: its file holds the server's outbound CA and that
    certificate, never the public roots it did not accept before
    (:func:`ai.common.utils.outbound.roots_pem`, ``public=False``), in every
    mode, as before (``require`` with one checks the certificate, as
    ``verify-ca`` does). With none of its own, the server's CA gives a file
    of the usual roots (certifi's) and that CA, to ``verify-ca`` and
    ``verify-full`` only: libpq reads a root file under ``require`` as a
    request to check the certificate, so a server CA must not turn a
    ``require`` connection to a self-signed database into one that refuses it.

    Args:
        fields: The fetched credential's fields, by their short names.
        mode: The sslmode in effect.

    Returns:
        The PEM text, or '' for no file.
    """
    # deferred: the outbound setting is read from the engine's launch line
    from ai.common.utils.outbound import connection_roots_pem, current

    own = str(fields.get('sslrootcert') or '').strip()
    if own:
        return connection_roots_pem(own, base='certifi', pinned=True, field='sslrootcert')
    operator = current()
    if mode in ('verify-ca', 'verify-full') and operator is not None and operator.ca_pem:
        return connection_roots_pem(base='certifi')
    return ''


def libpq_connect_args(fields: Mapping[str, Any], write_pem: Callable[[str], str]) -> Dict[str, Any]:
    """
    The libpq arguments a connection's TLS and session fields ask for.

    The engine's environment supplies nothing to a caller's connection, so
    every keyword libpq would otherwise take from a ``PG*`` variable, or from
    the engine user's own ``~/.postgresql`` files, is passed here.

    ``sslmode`` is the connection's, or libpq's own ``prefer`` where it names
    none. ``passfile`` and ``gssencmode`` are pinned: libpq otherwise reads a
    password file and Kerberos credentials from the engine's own environment
    when a login gives it none, which would be the engine's identity and not
    the caller's. A root certificate, a client certificate and a key the
    connection holds are written to files through ``write_pem`` (the root
    certificate with the server's outbound CA beside it, :func:`_root_certificates`),
    and each one
    it does not hold is pointed at a file that is never there
    (:func:`_no_file`), against ``PGSSLROOTCERT``, ``PGSSLCERT``,
    ``PGSSLKEY`` and, for the revocation list the form has no field for,
    ``PGSSLCRL``; where libpq takes ``sslcertmode`` (16 and later), a
    connection with no client certificate says so outright. ``options`` is
    the connection's or empty, never ``PGOPTIONS``. A verifying mode with no
    root certificate trusts the system's roots where libpq can read them (16
    and later). ``sslpassword`` and ``targetSessionAttrs`` are what the
    connection says and are left out where it says nothing, since libpq
    refuses an empty value for them.

    What cannot be closed from here is ``PGSERVICE`` with ``PGSERVICEFILE``:
    libpq refuses ``service=''`` ('definition of service "" not found') and
    the libpq psycopg2 links does not take ``servicefile``. A service
    definition can still fill a keyword that is not passed, which is why
    every keyword that carries a credential, a trust root or the session's
    options is passed.

    Args:
        fields: The fetched credential's fields, by their short names.
        write_pem: Writes one PEM text to a file and returns its path, keeping
            the path so its owner can remove the file later (see :func:`pem_file`).

    Returns:
        The arguments to pass psycopg2 (or SQLAlchemy's ``connect_args``),
        beside the address, the user and the database.
    """
    args: Dict[str, Any] = {
        'sslmode': fields.get('sslmode') or 'prefer',
        'passfile': os.devnull,
        'gssencmode': 'disable',
        # No revocation list of the engine's: the connection holds none, and PGSSLCRL is not the caller's
        'sslcrl': NO_FILE,
        # The session's options are the connection's, never PGOPTIONS
        'options': fields.get('options') or '',
    }
    roots = _root_certificates(fields, args['sslmode'])
    args['sslrootcert'] = write_pem(roots) if roots else NO_FILE
    for name in ('sslcert', 'sslkey'):
        args[name] = write_pem(str(fields[name])) if fields.get(name) else NO_FILE
    if args['sslcert'] == NO_FILE and _libpq_takes_sslcertmode():
        # Said outright where libpq takes it: this connection sends no client certificate
        args['sslcertmode'] = 'disable'
    if args['sslmode'] == 'verify-full' and args['sslrootcert'] == NO_FILE and _libpq_reads_system_roots():
        # A publicly trusted server needs the system's roots, which libpq reads only when asked by name.
        # Only for verify-full: libpq refuses the pair outright ('weak sslmode "verify-ca" may not be
        # used with sslrootcert=system'), and verify-ca with no root certificate is told to name one.
        args['sslrootcert'] = 'system'
    for name, arg in (
        ('sslpassword', 'sslpassword'),
        ('targetSessionAttrs', 'target_session_attrs'),
    ):
        if fields.get(name):
            args[arg] = fields[name]
    return args
