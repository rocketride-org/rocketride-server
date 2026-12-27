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

import os
from typing import Any, Dict

from depends import depends

# SQLAlchemy loads the psycopg2 driver when the engine connects, so the
# requirements are installed before that happens. This module is only imported
# on the run path (config mode imports the validator alone), so the install
# never runs while a user is merely opening the node's settings panel.
depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')

from sqlalchemy.engine import URL, Engine

from ai.common.database import NO_CONNECTION, DatabaseGlobalBase
from ai.common.database.logins import Login
from ai.common.database.tls import libpq_connect_args, libpq_hosts, pem_file

CONNECT_TIMEOUT = 30
"""Seconds libpq waits for a login before it gives up."""


class IGlobal(DatabaseGlobalBase):
    """PostgreSQL-specific global state, for PostgreSQL and the Supabase preset alike.

    The node holds no host, user or password: its service declares a
    ``postgres`` credential, which the node fetches when the pipeline starts
    and connects with, as it once did with its own settings. Everything else
    (schema reflection, type inference, each pipe's connection and its
    transactions) lives in the base.
    """

    def _connection_params(self, config: Dict[str, Any]) -> Dict[str, str]:
        """Return the database and the table, from the resolved node config.

        The resolver has applied the schema defaults and flattened the keys to
        their short names ('database', not 'postgresdb.database'). Where the
        server is and who logs in are the connection's. The database may be
        empty: the node then opens the one its connection allows.

        Args:
            config: The resolved node config.

        Returns:
            ``{database, table}``.
        """
        return {
            'database': (config['database'] or '').strip(),
            'table': config['table'].strip(),
        }

    def _open_engine(self, params: Dict[str, str], **kwargs: Any) -> Engine:
        """Fetch the node's PostgreSQL connection and open the engine on its login and the database it allows.

        Args:
            params: The node's connection params (the database and the table); an empty database is set to the
                one the connection allows.
            **kwargs: Further ``create_engine`` arguments, such as ``connect_args``.

        Returns:
            The engine.

        Raises:
            CredentialRefused: The connection does not allow the database, or hands no login.
        """
        creds = self.server.credentials('postgres')
        # The database and the login the connection allows, checked before any engine is created
        login = self._follow_connection(creds, params)
        return self._engine_on(login, params, **kwargs)

    def _engine_on(self, login: Login, params: Dict[str, str], **kwargs: Any) -> Engine:
        """Open an engine on one login of the node's connection, its hosts, TLS and the database it allows.

        Args:
            login: The login.
            params: The node's connection params, its database set.
            **kwargs: Further ``create_engine`` arguments, such as ``connect_args``.

        Returns:
            The engine.
        """
        fields = self.connection.fields
        url = URL.create(
            'postgresql+psycopg2',
            username=login.user,
            password=login.password,
            database=params['database'],
        )
        # A finite login timeout, so a server that accepts the socket and then stalls cannot hang the start;
        # the caller's own connect_args (validateConfig's 5-second probe) override it. The hosts and their ports
        # go to libpq as its own lists, so a host with its own port, or several hosts, connect
        connect_args = {
            'connect_timeout': CONNECT_TIMEOUT,
            **libpq_hosts(fields['host'], fields.get('port')),
            **libpq_connect_args(fields, self._pem_file),
        }
        connect_args.update(kwargs.pop('connect_args', {}))
        return self._create_engine(url, connect_args=connect_args, **kwargs)

    def _build_connection_url(self, params: Dict[str, str]) -> str:
        """Never asked: the engine is opened on the node's fetched connection (:meth:`_open_engine`)."""
        raise RuntimeError(NO_CONNECTION)

    def _pem_file(self, pem: str) -> str:
        """Write a certificate or key the connection holds to a file only this user can read, for libpq; endGlobal removes it."""
        path = pem_file(pem, prefix='rr-pg-')
        self.__dict__.setdefault('_pem_files', []).append(path)
        return path

    def beginGlobal(self) -> None:
        """Start as the base does; if the start fails, remove the certificate files at once, since endGlobal will not run."""
        try:
            super().beginGlobal()
        except BaseException:
            self.endGlobal()
            raise

    def endGlobal(self) -> None:
        """Dispose of the engines and remove the certificate files written for them."""
        super().endGlobal()
        for path in self.__dict__.pop('_pem_files', []):
            try:
                os.remove(path)
            except OSError:
                pass

    def _max_validation_attempts(self, config: Dict[str, Any]) -> int:
        """Return the EXPLAIN-validation retry count; the resolver bounded it to the schema's 1..20."""
        return config['max_attempts']

    def _db_description(self, config: Dict[str, Any]) -> str:
        """Return the user-provided database description (empty string if unset)."""
        return config['db_description'] or ''
