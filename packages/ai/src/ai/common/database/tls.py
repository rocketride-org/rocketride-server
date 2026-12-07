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
import tempfile

from typing import Any, Callable, Dict, Mapping

__all__ = ['pem_file', 'libpq_hosts', 'libpq_connect_args']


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


def _libpq_reads_system_roots() -> bool:
    """
    Whether the libpq psycopg2 links reads the system's trust roots for ``sslrootcert='system'``.

    libpq 16 is the first that does; without psycopg2, or with an older libpq, the answer is no.
    """
    try:
        import psycopg2
    except ImportError:
        return False
    return getattr(psycopg2, '__libpq_version__', 0) >= 160000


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


def libpq_connect_args(fields: Mapping[str, Any], write_pem: Callable[[str], str]) -> Dict[str, Any]:
    """
    The libpq arguments a connection's TLS and session fields ask for.

    ``sslmode`` is the connection's, or libpq's own ``prefer`` where it names
    none. ``passfile`` and ``gssencmode`` are pinned: libpq otherwise reads a
    password file and Kerberos credentials from the engine's own environment
    when a login gives it none, which would be the engine's identity and not
    the caller's. A root certificate, a client certificate and a key are
    written to files through ``write_pem``. A verifying mode with no root
    certificate trusts the system's roots where libpq can read them (16 and
    later); ``sslpassword``, ``options`` and
    ``targetSessionAttrs`` are what the connection says.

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
    }
    for name in ('sslrootcert', 'sslcert', 'sslkey'):
        if fields.get(name):
            args[name] = write_pem(str(fields[name]))
    if args['sslmode'] in ('verify-ca', 'verify-full') and 'sslrootcert' not in args and _libpq_reads_system_roots():
        # With no root certificate libpq reads only ~/.postgresql/root.crt; a publicly trusted server needs the system's
        args['sslrootcert'] = 'system'
    for name, arg in (
        ('sslpassword', 'sslpassword'),
        ('options', 'options'),
        ('targetSessionAttrs', 'target_session_attrs'),
    ):
        if fields.get(name):
            args[arg] = fields[name]
    return args
