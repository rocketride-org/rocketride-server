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
``store_postgres`` for its stores' sessions.
"""

import os
import tempfile

from typing import Any, Callable, Dict, Mapping

__all__ = ['pem_file', 'libpq_connect_args']


def pem_file(pem: str, prefix: str = 'rr-pg-') -> str:
    """
    Write a certificate or key a connection holds to a file for libpq to read.

    The file is made by ``mkstemp``, which creates it readable and writable
    by the engine's own user alone.

    Args:
        pem: The PEM text.
        prefix: The file name's prefix, so a node's files are its own to recognise.

    Returns:
        The file's path. Its caller removes it when the IGlobal that asked for it ends.
    """
    handle, path = tempfile.mkstemp(prefix=prefix, suffix='.pem')
    with os.fdopen(handle, 'w', encoding='utf-8') as out:
        out.write(pem)
    return path


def libpq_connect_args(fields: Mapping[str, Any], write_pem: Callable[[str], str]) -> Dict[str, Any]:
    """
    The libpq arguments a connection's TLS and session fields ask for.

    ``sslmode`` is the connection's, or libpq's own ``prefer`` where it names
    none. ``passfile`` and ``gssencmode`` are pinned: libpq otherwise reads a
    password file and Kerberos credentials from the engine's own environment
    when a login gives it none, which would be the engine's identity and not
    the caller's. A root certificate, a client certificate and a key are
    written to files through ``write_pem``; ``sslpassword``, ``options`` and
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
    for name, arg in (
        ('sslpassword', 'sslpassword'),
        ('options', 'options'),
        ('targetSessionAttrs', 'target_session_attrs'),
    ):
        if fields.get(name):
            args[arg] = fields[name]
    return args
