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
from typing import Any, Dict, Mapping

from ai.common.store import StoreGlobalBase

# How long the login may take, in seconds
CONNECT_TIMEOUT = 60


class CallerSession:
    """One caller's PostgreSQL session: the connection, and the lock a store holds while it uses it.

    Every store of the caller works on this one session, so they share one
    lock: a search's ``SET LOCAL`` and its query must not overlap another
    store's statement, which on separate connections could not happen.
    """

    def __init__(self, connection: Any, lock: Any) -> None:
        """Hold ``connection`` and the ``lock`` that serialises its statements."""
        self.connection = connection
        self.lock = lock

    def close(self) -> None:
        """Close the session; the IGlobal calls it when the caller's control ends."""
        self.connection.close()


class IGlobal(StoreGlobalBase):
    """One caller's PostgreSQL session, opened on the node's ``postgres`` connection, and the stores on it."""

    serverName: str = 'postgres'

    CREDENTIAL_TYPE = 'postgres'

    def _build_client(self, creds: Any) -> Any:
        """Log in to the connection's PostgreSQL as its user, on the node's database."""
        import threading

        import psycopg2

        from pgvector.psycopg2 import register_vector

        fields = creds.fields
        connection = psycopg2.connect(
            host=fields['host'],
            port=fields['port'],
            user=fields['user'],
            password=fields['password'],
            dbname=self.config['database'],
            sslmode=fields.get('sslmode') or 'prefer',
            connect_timeout=CONNECT_TIMEOUT,
        )
        # Reads must not hold transactions between calls
        connection.autocommit = True
        register_vector(connection)
        return CallerSession(connection, threading.RLock())

    def _open_store(self, logical_type: str, config: Mapping, bag: Dict[str, Any], client: Any = None):
        """Return the driver's Store on the caller's session."""
        from .postgres import Store

        return Store(logical_type, config, bag, client)
