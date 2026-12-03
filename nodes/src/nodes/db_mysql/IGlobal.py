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

# SQLAlchemy loads the pymysql driver when the engine connects, so the
# requirements are installed before that happens. This module is only imported
# on the run path (config mode imports the validator alone), so the install
# never runs while a user is merely opening the node's settings panel.
depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')

from ai.common.database import NO_CONNECTION, DatabaseGlobalBase


class IGlobal(DatabaseGlobalBase):
    """MySQL and MariaDB global state: one implementation for db_mysql and db_mariadb.

    The node holds no host, user or password: its service declares a
    ``mysql`` credential (db_mariadb a ``mariadb`` one), so the server
    resolves the keyring connection its caller's levels chose, and the base
    opens the engine on the egress proxy's login lane (``self.server.db_engine``)
    for the node's database. The dialect follows the connection: a ``mysql``
    connection's listener greets as MySQL and gets ``mysql+pymysql``, a
    ``mariadb`` one greets as MariaDB and gets ``mariadb+pymysql``, so the
    MariaDB variable names (``max_statement_time``) are used where they apply.
    The proxy logs in to the server with the connection's own user and
    password. Everything else (schema reflection, type inference, each pipe's
    connection and its transactions) lives in the base.
    """

    def _connection_params(self, config: Dict[str, Any]) -> Dict[str, str]:
        """Return the database and the table, from the resolved node config.

        The resolver has applied the schema defaults and flattened the keys to
        their short names ('database', not 'mysql.database'). Where the server
        is and who logs in are the connection's.

        Args:
            config: The resolved node config.

        Returns:
            ``{database, table}``.
        """
        return {
            'database': config['database'].strip(),
            'table': config['table'].strip(),
        }

    def _build_connection_url(self, params: Dict[str, str]) -> str:
        """Refuse: the node has no DSN of its own, only its connection (no config fallback, D4).

        Args:
            params: The connection params; not read.

        Raises:
            RuntimeError: Always: the node runs with no connection chosen.
        """
        raise RuntimeError(NO_CONNECTION)

    def _max_validation_attempts(self, config: Dict[str, Any]) -> int:
        """Return the EXPLAIN-validation retry count; the resolver bounded it to the schema's 1..20."""
        return config['max_attempts']

    def _db_description(self, config: Dict[str, Any]) -> str:
        """Return the user-provided database description (empty string if unset)."""
        return config['db_description'] or ''
