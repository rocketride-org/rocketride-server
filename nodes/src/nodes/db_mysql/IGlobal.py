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
import ssl
import tempfile
from typing import Any, Dict, Mapping

from depends import depends

# SQLAlchemy loads the pymysql driver when the engine connects, so the
# requirements are installed before that happens. This module is only imported
# on the run path (config mode imports the validator alone), so the install
# never runs while a user is merely opening the node's settings panel.
depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')

from sqlalchemy.engine import URL, Engine

from ai.common.database import NO_CONNECTION, DatabaseGlobalBase
from ai.common.database.logins import Login

#: How each TLS mode the connection names reaches PyMySQL: verify the certificate, verify the host name. ``disable``
#: turns TLS off; a mode absent here (allow, prefer, or none) uses TLS when the server offers it, unchecked, as
#: PyMySQL does by default
_TLS_MODES = {'require': (False, False), 'verify-ca': (True, False), 'verify-full': (True, True)}


def tls_mode(fields: Mapping[str, Any]) -> str:
    """
    The TLS mode a connection's fields ask for: ``require`` with a root certificate is ``verify-ca``.

    As the connection type documents for its Root certificate: a CA given with
    ``require`` is checked, as libpq checks it. A client certificate is sent
    over TLS only, so ``prefer`` (or no mode) with one requires TLS, as
    ``require`` does, rather than drop the certificate when the server
    offers no TLS.

    Args:
        fields: The fetched credential's fields.

    Returns:
        The mode, ``''`` when the connection names none.
    """
    mode = str(fields.get('sslmode') or '')
    if mode in ('', 'prefer') and fields.get('sslcert'):
        return 'require'
    if mode == 'require' and fields.get('sslrootcert'):
        return 'verify-ca'
    return mode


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
        is and who logs in are the connection's. The database may be empty:
        the node then opens the one its connection allows.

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
        """Fetch the node's MySQL or MariaDB connection and open the engine on its login and the database it allows.

        Args:
            params: The node's connection params (the database and the table); an empty database is set to the
                one the connection allows.
            **kwargs: Further ``create_engine`` arguments, such as ``connect_args``.

        Returns:
            The engine.

        Raises:
            CredentialRefused: The connection does not allow the database, or hands no login.
        """
        creds = self.server.credentials(self._kind())
        # The database and the login the connection allows, checked before any engine is created
        login = self._follow_connection(creds, params)
        return self._engine_on(login, params, **kwargs)

    def _kind(self) -> str:
        """The connection type and dialect: ``mariadb`` for db_mariadb, else ``mysql``."""
        return 'mariadb' if self.config.node.provider == 'rocketride.db_mariadb' else 'mysql'

    def _engine_on(self, login: Login, params: Dict[str, str], **kwargs: Any) -> Engine:
        """Open an engine on one login of the node's connection, its host, TLS and the database it allows.

        Args:
            login: The login.
            params: The node's connection params, its database set.
            **kwargs: Further ``create_engine`` arguments, such as ``connect_args``.

        Returns:
            The engine.
        """
        kind = self._kind()
        fields = self.connection.fields
        url = URL.create(
            f'{kind}+pymysql',
            username=login.user,
            password=login.password,
            host=fields['host'],
            port=int(fields['port']) if fields.get('port') else None,
            database=params['database'],
        )
        connect_args: Dict[str, Any] = {}
        mode = tls_mode(fields)
        tls = _TLS_MODES.get(mode)
        if tls is not None:
            # A context of the node's own, which PyMySQL takes as it is and requires TLS with: its option
            # arguments fall back to no TLS for ``require`` and drop the host name check without a CA
            connect_args['ssl'] = self._tls_context(fields, *tls)
        elif mode == 'disable':
            # PyMySQL tries TLS whenever the server offers it unless it is told not to
            connect_args['ssl_disabled'] = True
        connect_args.update(kwargs.pop('connect_args', {}))
        engine = self._create_engine(url, connect_args=connect_args, **kwargs)
        ca = str(fields.get('sslrootcert') or '').strip()
        if ca and tls is not None:
            _say_pinned_refusal(engine, ca)
        return engine

    def _tls_context(self, fields: Mapping[str, Any], verify_cert: bool, verify_host: bool) -> ssl.SSLContext:
        """
        The TLS context for a connection's mode: the usual trusted roots, with its root certificate beside them.

        Args:
            fields: The fetched credential's fields.
            verify_cert: Check the server's certificate.
            verify_host: Check the host name the certificate names.

        Returns:
            The context, with the connection's client certificate and key loaded when it names them.
        """
        # Step 1: the system's trusted roots, as PyMySQL's own context has them, with the server's outbound CA
        # and the connection's root certificate beside them (deferred: an engine-path import)
        from ai.common.utils.outbound import connection_context

        context = connection_context(
            str(fields.get('sslrootcert') or ''), base='system', pinned=True, field='sslrootcert'
        )
        # MySQL's self-generated certificates fail Python 3.13's strict X.509 check; PyMySQL turns it off too
        context.verify_flags &= ~ssl.VERIFY_X509_STRICT

        # Step 2: what the mode checks (the host name first: it needs the certificate checked)
        context.check_hostname = verify_host
        context.verify_mode = ssl.CERT_REQUIRED if verify_cert else ssl.CERT_NONE

        # Step 3: the client certificate, from files only this user can read (the loader reads files alone)
        if fields.get('sslcert'):
            context.load_cert_chain(
                self._pem_file(fields['sslcert']),
                keyfile=self._pem_file(fields['sslkey']) if fields.get('sslkey') else None,
                password=fields.get('sslpassword') or None,
            )
        return context

    def beginGlobal(self) -> None:
        """Start as the base does; a start that fails disposes of its engine and removes its certificate files.

        The engine calls no endGlobal for a start that fails, so the files a
        failed start wrote (a client key among them) are removed here.
        """
        try:
            super().beginGlobal()
        except BaseException:
            try:
                self.endGlobal()
            except Exception:
                pass
            raise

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


def _say_pinned_refusal(engine: Engine, ca: str) -> None:
    """
    Let a connect to a server whose certificate the connection's own CA does not sign say so, in words.

    The connection's CA is the only authority it trusts (beside the operator's), so a server with a public
    certificate is refused by TLS with OpenSSL's words; SQLAlchemy's ``handle_error`` hands that failure here,
    and the sentence is raised in its place, the original kept as its cause.

    Args:
        engine: The engine the node opened.
        ca: The connection's CA.
    """
    from sqlalchemy import event

    from ai.common.utils.outbound import pinned_refusal

    @event.listens_for(engine, 'handle_error')
    def _pinned(context: Any) -> Any:
        said = pinned_refusal(context.original_exception, ca)
        if said is not None:
            return ConnectionError(said)
        return None
