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
import tempfile
from typing import Any, Dict

from depends import depends

# SQLAlchemy loads the pymysql driver when the engine connects, so the
# requirements are installed before that happens. This module is only imported
# on the run path (config mode imports the validator alone), so the install
# never runs while a user is merely opening the node's settings panel.
depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')

from sqlalchemy.engine import URL, Engine

from ai.common.database import NO_CONNECTION, DatabaseGlobalBase

#: How each TLS mode the connection names reaches PyMySQL: verify the certificate, verify the host name. A mode
#: absent here (disable, allow, prefer, or none) connects without TLS, as the node did before
_TLS_MODES = {'require': (False, False), 'verify-ca': (True, False), 'verify-full': (True, True)}


class IGlobal(DatabaseGlobalBase):
    """MySQL and MariaDB global state: one implementation for db_mysql and db_mariadb.

    The node holds no host, user or password: its service declares a
    ``mysql`` credential (db_mariadb a ``mariadb`` one), which the node
    fetches when the pipeline starts and logs in with, as it once did with its
    own settings. db_mysql speaks ``mysql+pymysql`` and db_mariadb
    ``mariadb+pymysql``, so the MariaDB variable names (``max_statement_time``)
    are used where they apply. Everything else (schema reflection, type
    inference, each pipe's connection and its transactions) lives in the base.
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

    def _open_engine(self, params: Dict[str, str], **kwargs: Any) -> Engine:
        """Fetch the node's MySQL or MariaDB connection and open the engine on its login, as the node once did on its settings.

        Args:
            params: The node's connection params (the database and the table).
            **kwargs: Further ``create_engine`` arguments, such as ``connect_args``.

        Returns:
            The engine.
        """
        kind = 'mariadb' if getattr(getattr(self, 'glb', None), 'logicalType', '') == 'db_mariadb' else 'mysql'
        fields = self.server.credentials(kind).fields
        url = URL.create(
            f'{kind}+pymysql',
            username=fields['user'],
            password=fields.get('password') or '',
            host=fields['host'],
            port=int(fields['port']) if fields.get('port') else None,
            database=params['database'],
        )
        connect_args: Dict[str, Any] = {}
        tls = _TLS_MODES.get(str(fields.get('sslmode') or ''))
        if tls is not None:
            connect_args['ssl_verify_cert'], connect_args['ssl_verify_identity'] = tls
            for name, arg in (('sslrootcert', 'ssl_ca'), ('sslcert', 'ssl_cert'), ('sslkey', 'ssl_key')):
                if fields.get(name):
                    connect_args[arg] = self._pem_file(fields[name])
            if fields.get('sslpassword'):
                connect_args['ssl_key_password'] = fields['sslpassword']
            if 'ssl_ca' not in connect_args:
                # TLS on, with no CA of the connection's own: the usual trusted roots
                connect_args['ssl'] = {}
        connect_args.update(kwargs.pop('connect_args', {}))
        return self._create_engine(url, connect_args=connect_args, **kwargs)

    def _build_connection_url(self, params: Dict[str, str]) -> str:
        """Never asked: the engine is opened on the node's fetched connection (:meth:`_open_engine`)."""
        raise RuntimeError(NO_CONNECTION)

    def _pem_file(self, pem: str) -> str:
        """Write a certificate or key the connection holds to a file only this user can read; endGlobal removes it."""
        handle, path = tempfile.mkstemp(prefix='rr-mysql-', suffix='.pem')
        with os.fdopen(handle, 'w', encoding='utf-8') as out:
            out.write(pem)
        self.__dict__.setdefault('_pem_files', []).append(path)
        return path

    def endGlobal(self) -> None:
        """Dispose of the engine and remove the certificate files written for it."""
        engine, self.engine = getattr(self, 'engine', None), None
        if engine is not None:
            engine.dispose()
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
