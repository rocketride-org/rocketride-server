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
import re
import urllib.parse
from typing import Any, Dict, Optional

from depends import depends

# SQLAlchemy loads the clickhouse driver when the engine connects, so the
# requirements are installed before that happens. This module is only imported
# on the run path (config mode imports the validator alone), so the install
# never runs while a user is merely opening the node's settings panel.
depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')

from sqlalchemy import event
from sqlalchemy.engine import Engine

from ai.common.database import DatabaseGlobalBase
from ai.common.database.tls import pem_file
from ai.common.utils import parse_bool
from ai.common.utils.outbound import connection_roots_pem, roots_pem
from rocketlib.credentials import Credential

#: The credential type the node asks the server for (services.json "credentials")
CONNECTION_TYPE = 'clickhouse'

# clickhouse-driver inlines bind values client-side, so wherever ClickHouse repeats the statement or its
# input it repeats the caller's values. The message is cut at the first of these.
_CLICKHOUSE_DETAIL = re.compile(
    r"""
        Stack\ trace:
      | failed\ at\ position
      | while\ processing\ query:
      | ,\ required\ columns:
      | while\ processing:\ '
      | :\ While\ processing\s
      | :\ while\ executing\ 'FUNCTION[ ]
      | [Ii]n\ scope\s
      | [Ii]n\ query\s
      | \ here:\s
      | \ before:\ '
      | (?<=')\ at:\s
      | (?<=deduce\ template\ of\ expression):\s
      | (?<=\(result\ column\ not\ found\)):\s
      | (?:\n:\ ?)?\nRow\ \d+:\nColumn\ \d+,
    """,
    re.VERBOSE,
)
# clickhouse-driver puts a subclass name in front of the server text (`DB::ParsingException. DB::ParsingException: ...`).
_DRIVER_PREFIX = re.compile(r'\ADB::\w*Exception\.\ (?=DB::\w*Exception:)')
_CLASS_ONLY = re.compile(r'DB::\w*Exception:?\.?')
_THROW_IF = 395
_RUNTIME_CONTEXT = ": while executing 'FUNCTION "


def _server_exception(exc: Exception) -> Optional[BaseException]:
    """Return the driver's ``ServerException`` inside ``exc``, or None.

    clickhouse-sqlalchemy keeps it in ``.orig``; ``clickhouse_driver.dbapi`` raises an error whose only
    argument is the ``ServerException``.
    """
    orig = getattr(exc, 'orig', None)
    if orig is None:
        orig = exc
    args = getattr(orig, 'args', ())
    inner = args[0] if isinstance(args, (list, tuple)) and len(args) == 1 else None
    for candidate in (orig, inner):
        message = getattr(candidate, 'message', None)
        if isinstance(getattr(candidate, 'code', None), int) and isinstance(message, str) and message.strip():
            return candidate
    return None


def _disconnect_driver(dbapi_connection: Any, connection_record: Any) -> None:
    """Close the TCP connection behind a DBAPI connection SQLAlchemy is closing.

    clickhouse-sqlalchemy's native DBAPI connection does nothing on ``close()``, and clickhouse-driver's client has
    no finalizer, so without this the socket of a pipe that ended would stay open until the garbage collector freed
    the client. SQLAlchemy fires the pool ``close`` event for every connection it closes, an invalidated one too.

    Args:
        dbapi_connection: The clickhouse-sqlalchemy connection, whose ``transport`` is the driver's client.
        connection_record: SQLAlchemy's record of it; not used.
    """
    # Step 1: the driver's client, when the connection carries one (a connect that failed half-way may not)
    transport = getattr(dbapi_connection, 'transport', None)
    if transport is None:
        return
    # Step 2: disconnect it; a socket the server already dropped is no failure of the close
    try:
        transport.disconnect()
    except Exception:
        pass


def _host_with_port(host: str, port: Optional[int]) -> str:
    """Join the connection's host and port as the DSN takes them, a bare IPv6 literal bracketed.

    Args:
        host: The connection's host, stripped and not empty.
        port: The connection's port, or None for the driver's default (9000, or 9440 with TLS).

    Returns:
        ``host`` alone without a port, else ``host:port``; a bare IPv6 literal bracketed in both.

    Raises:
        ValueError: The host carries a port of its own beside the connection's port.
    """
    if not host.startswith('[') and host.count(':') > 1:
        # A bare IPv6 literal: brackets keep its colons apart from a port's, with or without one, and SQLAlchemy
        # parses no DSN whose host is an unbracketed ``::1``
        host = f'[{host}]'
    if port is None:
        return host
    if host.startswith('['):
        has_port = ']' in host and ':' in host.split(']', 1)[1]
    else:
        has_port = ':' in host
    if has_port:
        raise ValueError(
            "ClickHouse: the ClickHouse connection's host carries a port and its Port is set too; give the port in "
            'one of them'
        )
    return f'{host}:{port}'


class IGlobal(DatabaseGlobalBase):
    """ClickHouse-specific global state.

    Implements the two abstract methods that carry ClickHouse knowledge:
    how to read connection params from the node config, and how to build a
    clickhouse-sqlalchemy DSN from those params.  Everything else (schema
    reflection, type inference, each pipe's connection) lives in the base;
    ``_create_engine`` adds only the driver disconnect ClickHouse needs.

    The DSN uses the native TCP interface (``clickhouse+native://``, default
    port 9000) via the ``clickhouse-driver`` backend.  ClickHouse has no
    foreign keys; ``clickhouse-sqlalchemy`` reflects an empty FK list and a
    best-effort primary key, so the dialect-agnostic base works unchanged.

    The host, port, user, password and TLS are the node's ClickHouse
    connection's, fetched once in beginGlobal and held on the instance until
    endGlobal; the database and the table are the node's. The database is a
    scoped setting: the connection must allow it, and a node that names none
    takes the one database the connection allows. It is checked once, at the
    start; statements naming another database are not checked.
    """

    #: The connection's login (host, user, password, tls), held from the start to endGlobal; None before the fetch.
    #: The base's ``connection`` is a Credential's place, which ``check_databases`` reads, and stays None here
    login: Optional[Dict[str, str]] = None

    #: The fetched connection, held only from the fetch to the start's database check (``_connection_params``)
    _database_scope: Optional[Credential] = None

    def beginGlobal(self) -> None:
        """Fetch the node's ClickHouse connection, then start as the base does.

        Raises:
            ValueError: No connection could be had (the server's words, and what to do), or it holds no usable
                host. Never quotes a password.
            CredentialRefused: The connection does not allow the node's database, or allows no one database for
                a node that names none (``_connection_params``).
        """
        # The node's config is resolved first: one its schema refuses stops the start before anything is fetched
        _ = self.config
        self.login = self._fetch_connection()
        try:
            super().beginGlobal()
        except BaseException:
            # The engine calls no endGlobal for a start that fails: it runs here, so the login is let go and the
            # roots file written for the driver is removed at once
            self.endGlobal()
            raise

    def endGlobal(self) -> None:
        """Dispose of the engine as the base does, let the connection's login go, and remove the roots file."""
        try:
            super().endGlobal()
        finally:
            self.login = None
            self._database_scope = None
            for path in self.__dict__.pop('_pem_files', []):
                try:
                    os.remove(path)
                except OSError:
                    pass

    def validateConfig(self):
        """Probe nothing at the save: the host and login are the connection's, which only a start fetches and checks."""

    def _fetch_connection(self) -> Dict[str, str]:
        """
        The node's ClickHouse connection, fetched from the server for this control, as ``_connection_params`` reads it.

        The Credential is held as ``_database_scope`` only until the start checks the database against it
        (``_connection_params``). The login goes only to the connection's server, over ClickHouse's native
        protocol, so its host is a host name or address, never a URL: one written as a URL (the HTTP interface's
        ``http://host:8123``) is refused in words rather than read as a host. Whether the login crosses the network
        encrypted is the connection's own TLS switch.

        Returns:
            ``{'host', 'user', 'password', 'tls'}``: the host joined with the connection's port, an empty user
            read as ``default``, the password as given, and ``tls`` as the flag string ``_build_connection_url``
            reads.

        Raises:
            ValueError: No connection could be had (the server's words, and what to do), or its host is empty,
                a URL, holds a character that would change the DSN (``/ @ ? # \\`` or whitespace), or carries a
                port beside the connection's Port. Never quotes a password or the host.
        """
        try:
            connection = self.server.credentials(CONNECTION_TYPE)
        except Exception as e:
            raise ValueError(
                f'ClickHouse signs in with its ClickHouse connection, but none could be had ({e}); choose a '
                'connection for this node in its settings, or add one under Settings > Agent Connections'
            ) from None
        fields = connection.fields
        host = str(fields.get('host') or '').strip()
        if not host:
            raise ValueError("ClickHouse: the ClickHouse connection's host is empty")
        if any(char in '/@?#\\' or char.isspace() for char in host):
            # A scheme, a path, a login, a query or a fragment in the host would change the DSN it is put into: a
            # '?' starts the driver's options (alt_hosts, secure), so a host could add a host or turn TLS off. A DSN
            # that does not parse is quoted whole, password included, by SQLAlchemy's error: refused here, naming
            # no value
            raise ValueError(
                "ClickHouse: the ClickHouse connection's host must be a host name or address, not a URL: the node "
                "speaks ClickHouse's native protocol (port 9000, or 9440 with TLS), not HTTP"
            )
        port = fields.get('port')
        self._database_scope = connection
        return {
            'host': _host_with_port(host, int(port) if port not in (None, '') else None),
            'user': str(fields.get('user') or '').strip() or 'default',
            # Do not strip: whitespace is valid in passwords
            'password': str(fields.get('password') or ''),
            # A row saved by an API or CLI client may hold the flag as a string or a number ("true", 1, "1"): read
            # by identity those would connect in plain text
            'tls': 'true' if parse_bool(fields.get('tls')) else '',
        }

    def _create_engine(self, url: str, **kwargs: Any) -> Engine:
        """Return the base's engine, made to disconnect the driver whenever SQLAlchemy closes a connection.

        Args:
            url: The SQLAlchemy DSN.
            **kwargs: Further ``create_engine`` arguments.

        Returns:
            The engine.
        """
        # The base pools nothing; the listener makes "closed" mean the socket is closed for this driver too
        engine = super()._create_engine(url, **kwargs)
        event.listen(engine, 'close', _disconnect_driver)
        return engine

    def _connection_params(self, config: Dict[str, Any]) -> Dict[str, str]:
        """Map the fetched connection and the resolved node config to a flat ClickHouse connection-params dict.

        The host, user, password and tls are the connection's, fetched in
        beginGlobal (``_fetch_connection``). The database and the table are
        the node's: the resolver has applied the schema defaults and flattened
        the keys to their short names ('database', not 'clickhouse.database').
        The database has no default: one the node leaves empty is the one the
        connection allows, and the connection must allow the database used.

        Args:
            config: The control's resolved config.

        Returns:
            ``{host, user, password, tls, database, table}``.

        Raises:
            ValueError: No connection was fetched.
            CredentialRefused: The connection does not allow the node's database, or the node names none and the
                connection allows no one database (code ``not_allowed``, naming the connection).
        """
        scope = self._database_scope
        if self.login is None or scope is None:
            raise ValueError(
                'ClickHouse signs in with its ClickHouse connection, but none was fetched; the node fetches it when '
                'it starts'
            )
        database = (config['database'] or '').strip() or scope.only('database')
        scope.require('database', database)
        # The connection's database list decides the database the node signs in to, and nothing more: the
        # Credential is dropped here and never becomes the base's ``connection``, so ``check_databases`` does not
        # run per statement. A statement naming another database (``other.table``) is not checked for ClickHouse:
        # ``ai.common.database.sql_databases`` has no reader for its dialect, and with one held every statement on
        # a connection allowing only some databases would be refused. The database user's grants are the wall.
        self._database_scope = None
        return {
            **self.login,
            'database': str(database),
            'table': config['table'].strip(),
        }

    def _build_connection_url(self, params: Dict[str, str]) -> str:
        """Build a clickhouse-sqlalchemy native-TCP DSN, enabling TLS when requested."""
        # URL-encode user / password / database so reserved characters
        # (e.g. @, /, #, :) can't break the SQLAlchemy connection string.
        user = urllib.parse.quote_plus(params['user'])
        password = urllib.parse.quote_plus(params['password'])
        database = urllib.parse.quote_plus(params['database'])

        host = params['host']
        if params.get('tls'):
            # TLS is required by managed services such as ClickHouse Cloud, whose
            # native-protocol TLS port is 9440. Default to it when the user did
            # not pin an explicit port, so a bare cloud hostname just works.
            # Port detection is bracket-aware: a bracketed IPv6 literal (e.g.
            # [::1]) only carries a port when a ':' follows the closing ']'.
            if host.startswith('['):
                has_port = ']' in host and ':' in host.split(']', 1)[1]
            else:
                has_port = ':' in host
            if not has_port:
                host = f'{host}:9440'
            # ?secure=true is clickhouse-driver's own wire-level parameter name for
            # enabling TLS; it is unrelated to the node's "tls" config field.
            url = f'clickhouse+native://{user}:{password}@{host}/{database}?secure=true'
            # clickhouse-driver's ca_certs replaces the roots it would load, so the file holds the system's roots
            # and the operator's CA (RR_OUTBOUND_CA_FILE); without that setting the driver's defaults stand
            if roots_pem(public=False).strip():
                ca_file = self._pem_file(connection_roots_pem(base='system'))
                url += '&ca_certs=' + urllib.parse.quote(ca_file, safe='')
            return url

        # Plaintext native (e.g. a local server); defaults to port 9000 when the
        # host carries no explicit port. SQLAlchemy handles host:port correctly.
        return f'clickhouse+native://{user}:{password}@{host}/{database}'

    def _pem_file(self, pem: str) -> str:
        """Write the roots file the driver reads to a file only this user can read; endGlobal removes it."""
        # The shared writer removes a file whose write fails, which nothing here would record
        path = pem_file(pem, prefix='rr-clickhouse-')
        self.__dict__.setdefault('_pem_files', []).append(path)
        return path

    def _max_validation_attempts(self, config: Dict[str, Any]) -> int:
        """Return the EXPLAIN-validation retry count; the resolver bounded it to the schema's 1..20."""
        return config['max_attempts']

    def _db_description(self, config: Dict[str, Any]) -> str:
        """Return the user-provided database description, always as a string."""
        return config['db_description'] or ''

    def _format_db_error(self, exc: Exception) -> str:
        """Return ``Error <code>: <class>: <sentence>`` for a ClickHouse server error.

        Everything ClickHouse repeats from the statement or its input is removed, because it carries the bound
        values. A ``throwIf`` message is the caller's own text and comes back whole. An error without a
        driver ``.code`` and ``.message`` goes to the shared formatter.
        """
        server = _server_exception(exc)
        if server is None:
            return super()._format_db_error(exc)
        code, text = server.code, _DRIVER_PREFIX.sub('', server.message, count=1)
        if code == _THROW_IF and _RUNTIME_CONTEXT in text:
            return f'Error {code}: {text.partition(_RUNTIME_CONTEXT)[0]}'.strip()
        cut = _CLICKHOUSE_DETAIL.search(text)
        text = (text[: cut.start()] if cut else text).strip()
        if _CLASS_ONLY.fullmatch(text):
            text += " (the server's message only repeated the statement)"
        return f'Error {code}: {text}'
