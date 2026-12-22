# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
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

# ------------------------------------------------------------------------------
# This class controls the data shared between all threads for the task
# ------------------------------------------------------------------------------
import os

from typing import Any, Dict, Mapping

from ai.common.database.logins import login_of
from ai.common.database.tls import libpq_connect_args, libpq_hosts, pem_file
from ai.common.store import StoreGlobalBase

# How long the login may take, in seconds
CONNECT_TIMEOUT = 60


class Login:
    """What the caller's connection says to log in with; each store opens its own session with it.

    A store's session is its own, as it was before the proxy: a search's
    ``SET LOCAL`` and its query stay on one connection, which the store's own
    lock keeps to itself.
    """

    def __init__(self, params: Dict[str, Any]) -> None:
        """Hold the login ``params`` psycopg2 takes; nothing is read from them anywhere else."""
        self._params = params

    def connect(self) -> Any:
        """Open a session: reads hold no transaction between calls, and the vector type is registered on it."""
        import psycopg2

        from pgvector.psycopg2 import register_vector

        connection = psycopg2.connect(**self._params)
        connection.autocommit = True
        register_vector(connection)
        return connection


class IGlobal(StoreGlobalBase):
    """The PostgreSQL login of one caller, from the node's ``postgres`` connection, and the stores on it."""

    serverName: str = 'postgres'

    CREDENTIAL_TYPE = 'postgres'

    # Its service scopes the database, which the node names (or takes from its connection when the
    # connection allows exactly one)
    SCOPED_SETTINGS = ('database',)

    def _build_client(self, creds: Any) -> Any:
        """Take the login from the connection: its server, its user and its TLS settings, on the node's database.

        The user is the write login when the connection hands one (its May write is on), else the read-only
        user, and then the node writes nothing (``may_write``). The database is the one the node names, or
        the connection's one, checked against the connection before this is called (``scoped``).
        """
        fields = creds.fields
        login = login_of(creds)
        self.may_write = login.may_write
        params: Dict[str, Any] = {
            'user': login.user,
            'password': login.password,
            'dbname': self.scoped['database'],
            'connect_timeout': CONNECT_TIMEOUT,
        }
        # The field holds up to eight hosts, each with its own port where it differs: libpq
        # reads a port only from its own keyword, so the hosts and the ports go as two lists
        params.update(libpq_hosts(fields['host'], fields['port']))
        # Its TLS settings, and the libpq fallbacks pinned, as every node on a postgres connection reads them
        try:
            params.update(libpq_connect_args(fields, self._pem_file))
        except BaseException:
            # A start that fails here never reaches endGlobal: the files written so far go now
            self._remove_pem_files()
            raise
        return Login(params)

    def _pem_file(self, pem: str) -> str:
        """Write a certificate or key the connection holds to a file for libpq; endGlobal removes it."""
        path = pem_file(pem, prefix='rr-pgvector-')
        self.__dict__.setdefault('_pem_files', []).append(path)
        return path

    def endGlobal(self) -> None:
        """Close the stores and the login (the base does), then remove the certificate files written for it."""
        super().endGlobal()
        self._remove_pem_files()

    def _remove_pem_files(self) -> None:
        """Remove the certificate and key files written for the login."""
        for path in self.__dict__.pop('_pem_files', []):
            try:
                os.remove(path)
            except OSError:
                # A file already gone is gone; nothing else can be done with it
                pass

    def _open_store(self, logical_type: str, config: Mapping, bag: Dict[str, Any], client: Any = None):
        """Return the driver's Store on a session of its own, opened with the caller's login."""
        from .postgres import Store

        return Store(logical_type, config, bag, client)
