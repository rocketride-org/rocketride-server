# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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

"""
The database door's backend: one ``self.database`` handle's connection to its target.

A small store for a pipeline's own data. An operation sends one statement and
answers its rows as JSON values: at most :data:`MAX_REPLY_BYTES` of them,
within :data:`OPERATION_SECONDS`. A larger result is refused in words, never
cut. The operations:

- ``execute``: one statement, in the open transaction or as a unit of its own
  (committed when it succeeds, rolled back when it fails);
- ``read``: one statement, read-only, its work always rolled back;
- ``explain``: whether the database can plan a statement, ``{valid, error}``;
- ``schema``: the target's tables, columns, primary keys and foreign keys;
- ``begin``, ``commit``, ``rollback``: the handle's transaction.

A transaction that ends in a failure (a statement past its time limit, the
connection lost, the database rolling the whole transaction back under a
failed statement) leaves the handle "ended by failure": every statement is
refused as ``aborted`` until the node acknowledges it, so the rest of a batch
is never run outside its transaction and saved statement by statement.
The statement whose failure ended it (past its time limit, or one the database
rolled the whole transaction back with, in the database's own words) is
answered as ``not_committed``, so the node's record of the transaction ends
with the handle's. ``rollback`` acknowledges it and succeeds; ``commit`` acknowledges it and is
refused as ``aborted_commit`` (nothing was committed); ``begin`` acknowledges it
and opens a new transaction. A statement outside any transaction is a unit of
its own, whatever fails.

The statement rules are :mod:`ai.common.database.statements`; the connection,
its transaction and its savepoints are ``PipeConnection``; the values on the
wire are :mod:`.values`. PostgreSQL through psycopg2, and SQLite files on a
server of one's own.
"""

from __future__ import annotations

import datetime
import json
import logging
import time
from contextlib import contextmanager
from decimal import Decimal
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from sqlalchemy import create_engine, event, inspect
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from ai.common.database import db_connection as pipe
from ai.common.database import statements as rules
from ai.common.database.db_global_base import format_db_error, read_only_connection

from . import backend as door
from . import sqlite_guard
from .backend import MAX_REPLY_BYTES, MAX_ROWS, OPERATION_SECONDS, DoorConnectFailure, DoorQueryFailure, Target
from .values import decode_params, encode_rows

_log = logging.getLogger(__name__)

#: Rows a result holds when the node names no ``maxRows``.
DEFAULT_ROWS = 1000

#: Seconds a connect may take.
CONNECT_SECONDS = 10

# The sentences a node is told. Each is fixed text: none carries a statement, a value, a host or a password.
_CLOSED = 'This database door is closed.'
_CONNECT_FAILED = 'The database could not be reached. Try again; if it keeps failing, the server log names the cause.'
_CONNECTION_GONE = (
    'The connection to the database was lost, so a transaction open on this handle ended with it and was rolled '
    'back; if it was lost while a COMMIT was being answered, whether that commit applied is not known.'
)
_TOO_LARGE = (
    f'The result is larger than {MAX_REPLY_BYTES} bytes, the most one database door reply holds: nothing of it was '
    'returned. Ask for fewer rows or fewer columns (a LIMIT, a narrower SELECT).'
)
_TOO_MANY_ROWS = 'The result holds more than {max_rows} rows ("maxRows"): nothing of it was returned.'
_TIMED_OUT = (
    'The statement ran past its time limit '
    f'(its "timeout", or {OPERATION_SECONDS:g} seconds, the longest a database door operation may run).'
)
_TIMED_OUT_IN_TRANSACTION = (
    'A statement ran past its time limit inside the transaction, so the transaction was rolled back: '
    'nothing of it was committed. No statement runs on this handle until that is acknowledged: send rollback, or '
    'begin to open a new transaction.'
)
_ROLLED_BACK_BY_THE_DATABASE = (
    'With this statement the database rolled back the whole transaction: nothing of it was committed, and no '
    'statement runs on this handle until that is acknowledged: send rollback, or begin to open a new transaction.'
)
_NOT_CONFORMING = 'standard_conforming_strings is off on this database, which the database door does not take.'
_NO_SQLITE_MODES = 'This database is SQLite, whose transactions have no READ ONLY or DEFERRABLE mode.'
_SET_TRANSACTION = 'SET TRANSACTION sets the modes of the transaction begin opened, and none is open on this door.'
# The reply of a statement that answers no rows (begin, commit, SET TRANSACTION).
_EMPTY: Dict[str, Any] = {'columns': [], 'rows': [], 'affectedRows': 0}

#: The shared connection's errors, and the kind each travels as; AbortedCommitError first (it is both of the next two).
_KINDS: Tuple[Tuple[type, str], ...] = (
    (pipe.AbortedCommitError, door.KIND_ABORTED_COMMIT),
    (pipe.GeneratedQueryInTransactionError, door.KIND_GENERATED_IN_TRANSACTION),
    (pipe.TransactionAbortedError, door.KIND_ABORTED),
    (pipe.TransactionLostError, door.KIND_LOST),
    (pipe.NoTransactionOpenError, door.KIND_NO_TRANSACTION),
    (pipe.TransactionNotCommittedError, door.KIND_NOT_COMMITTED),
)


def _failure(exc: BaseException) -> Optional[DoorQueryFailure]:
    """A failure as the node is told it, by kind; None for what is not the database's (a ValueError is a refusal)."""
    # Step 1: an error of the shared connection's own (no transaction open, an aborted one, a lost one): its
    # kind, in its own words
    for cls, kind in _KINDS:
        if isinstance(exc, cls):
            generated = kind == door.KIND_GENERATED_IN_TRANSACTION
            return DoorQueryFailure(kind, pipe.GENERATED_QUERY_IN_TRANSACTION if generated else str(exc))
    # Step 2: anything that is not the database's is not ours to name: the caller raises it as it is
    orig = getattr(exc, 'orig', None)
    if not isinstance(exc, SQLAlchemyError) and orig is None:
        return None
    # PostgreSQL's cancelled statement (57014), SQLite's interrupted one
    if getattr(orig, 'pgcode', None) == '57014' or 'interrupted' in str(orig).lower():
        return DoorQueryFailure(door.KIND_TIMEOUT, _TIMED_OUT)
    # Step 3: the connection went away under the statement
    if getattr(exc, 'connection_invalidated', False) or type(exc).__name__ == 'PendingRollbackError':
        return DoorQueryFailure(door.KIND_LOST, _CONNECTION_GONE)
    # Step 4: the database refused the statement: its own message, with the statement's text left out
    return DoorQueryFailure(door.KIND_QUERY, format_db_error(exc))


def _flag(args: Dict[str, Any], name: str) -> Optional[bool]:
    """A true-or-false argument; None when it is not named."""
    value = args.get(name)
    if value is not None and not isinstance(value, bool):
        raise ValueError(f'"{name}" must be true or false')
    return value


def _seconds(args: Dict[str, Any]) -> float:
    """``timeout``: the seconds the operation may run, never more than OPERATION_SECONDS."""
    value = args.get('timeout')
    if value is None:
        return OPERATION_SECONDS
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ValueError('"timeout" must be a positive number of seconds')
    return min(float(value), OPERATION_SECONDS)


def _statement(args: Dict[str, Any], dialect: str) -> rules.Statement:
    """``sql``: the call's one statement, parsed."""
    sql = args.get('sql')
    if not isinstance(sql, str) or not sql.strip():
        raise ValueError('"sql" must be a non-empty string')
    return rules.parse_statement(sql, dialect)


def _shape(args: Dict[str, Any]) -> Tuple[Optional[List[Any]], str, int]:
    """``params``, ``rowMode`` and ``maxRows``: the values for ``$1..$n``, ``object`` or ``array``, and the row cap."""
    # Step 1: the values to bind. They arrive as JSON, with bytes, decimals, dates and times as tagged values
    # (values.py); decode_params turns those back into the Python types the driver binds
    params = args.get('params')
    if params is not None:
        if not isinstance(params, list):
            raise ValueError('"params" must be an array of values for $1..$n')
        params = decode_params(params)
        for index, value in enumerate(params, start=1):
            if isinstance(value, dict):
                raise ValueError(f'"params" ${index} is an object: send it as JSON text, ${index}::jsonb.')
    # Step 2: how each row comes back: an object by column name, or an array in column order
    mode = args.get('rowMode') or 'object'
    if mode not in ('object', 'array'):
        raise ValueError("\"rowMode\" must be 'object' or 'array'")
    # Step 3: the most rows the node will take; one more than that is an overflow, never a cut result
    rows = args.get('maxRows')
    if rows is None:
        return params, mode, DEFAULT_ROWS
    if isinstance(rows, bool) or not isinstance(rows, int) or rows < 1:
        raise ValueError('"maxRows" must be a positive whole number')
    # One past the cap may be asked for: a caller that wants MAX_ROWS rows asks one more to learn of a cut
    if rows > MAX_ROWS + 1:
        raise DoorQueryFailure(door.KIND_OVERFLOW, f'"maxRows" is {rows}; a result may hold at most {MAX_ROWS} rows.')
    return params, mode, rows


def _sqlite_value(value: Any) -> Any:
    """A bound value as SQLite takes it: a decimal, a datetime, a date or a time as text; anything else as it is."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime.datetime):
        return value.isoformat(' ')
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat()
    return value


def _reflect(conn: Connection) -> Dict[str, Any]:
    """The database's tables as ``schema`` answers them: ``{tables, primary_key, foreign_keys}``, each by table."""
    # SQLAlchemy's inspector asks the database's own catalog; the three maps below are keyed by table name
    found = inspect(conn)
    tables = found.get_table_names()
    foreign = {
        table: [
            {
                'columns': list(key['constrained_columns']),
                'referred_table': key['referred_table'],
                'referred_columns': list(key['referred_columns']),
            }
            for key in found.get_foreign_keys(table)
        ]
        for table in tables
    }
    return {
        'tables': {
            table: [
                {'name': column['name'], 'type': str(column['type']), 'nullable': bool(column.get('nullable', True))}
                for column in found.get_columns(table)
            ]
            for table in tables
        },
        'primary_key': {
            table: list(found.get_pk_constraint(table).get('constrained_columns') or []) for table in tables
        },
        'foreign_keys': foreign,
    }


class DatabaseBackend:
    """One ``self.database`` handle's connection to its target; nothing connects until its first operation."""

    def __init__(self, target: Target) -> None:
        """Build the target's engine (no pool, one connection a handle); a URL not of its dialect is a ValueError."""
        # Step 1: what the handle reaches
        if target.dialect not in door.DIALECTS:
            raise ValueError(f'The database door does not speak the {target.dialect} dialect.')
        self.dialect = target.dialect
        self._key = target.key
        self._postgres = self.dialect == 'postgresql'
        # The URL is parsed here, so a parse error (whose message quotes it) never leaves
        try:
            # Step 2: the engine. NullPool: the handle has one connection of its own and shares none. hide_parameters
            # keeps bound values out of SQLAlchemy's error text. On PostgreSQL the TLS rule for the hosted server is
            # added to the target's own connect arguments (backend.pg_connect_args)
            url = make_url(target.url)
            if url.get_backend_name() not in (('postgresql', 'postgres') if self._postgres else ('sqlite',)):
                raise ValueError
            connect_args: Dict[str, Any] = {'check_same_thread': False}
            if self._postgres:
                connect_args = {'connect_timeout': CONNECT_SECONDS, 'client_encoding': 'UTF8'}
                connect_args.update(door.pg_connect_args(url.host or ''))
            url = url.set(drivername='postgresql+psycopg2' if self._postgres else 'sqlite+pysqlite')
            self._engine = create_engine(url, poolclass=NullPool, hide_parameters=True, connect_args=connect_args)
        except Exception:
            raise ValueError(f'The database door could not build a {self.dialect} engine for its target.') from None
        # Step 3: every connection the engine opens goes through the two hooks at the bottom of this class
        event.listen(self._engine, 'do_connect', self._on_do_connect)
        event.listen(self._engine, 'connect', self._on_connect)
        if not self._postgres:
            # SQLAlchemy's begin opens the transaction in SQLite at once
            event.listen(self._engine, 'begin', lambda conn: conn.exec_driver_sql('BEGIN'))
        # Step 4: the handle's one connection. PipeConnection (ai.common.database) connects on first use and owns the
        # transaction and its savepoints: a unit that commits or rolls back whole, begin, finish, close
        self._pc = pipe.PipeConnection(self._engine)
        self._closed = False
        # The connection an operation runs on, for cancel(); SQLite's statement deadline
        self._dbapi: Any = None
        self._deadline: Optional[float] = None
        # The seconds the running operation may take (_seconds)
        self._seconds = OPERATION_SECONDS

    @property
    def in_transaction(self) -> bool:
        """Whether a transaction ``begin`` opened is open on the handle."""
        return self._pc.in_transaction

    def call(self, op: str, args: Dict[str, Any], data: Optional[bytes]) -> Tuple[Dict[str, Any], Optional[bytes]]:
        """
        Run one operation (``execute``, ``read``, ``explain``, ``schema``, ``begin``, ``commit``, ``rollback``).

        Returns the reply body and no payload. Raises ``DoorRefusal`` for a closed handle, ``DoorQueryFailure`` for
        the database's failure or the operation's own bound, ``ValueError`` for arguments or a statement refused.
        """
        # Step 1: the request has the shape of one, the handle is open, and the operation is one of ours
        if not isinstance(args, dict):
            raise ValueError('The arguments must be an object')
        if self._closed:
            raise door.DoorRefusal(_CLOSED)
        handler = self._OPS.get(op)
        if handler is None:
            raise ValueError(f'"{op}" is not an operation of the database door')
        # Step 2: run it. The deadline is for SQLite, whose statements a progress handler stops (_on_connect);
        # PostgreSQL stops its own (statement_timeout, set in _bound and _reading)
        self._seconds = _seconds(args)
        self._deadline = time.monotonic() + self._seconds
        # Whether the operation starts inside the handle's transaction, to tell below a transaction it ended
        held = self._pc.in_transaction
        try:
            return handler(self, args), None
        # Step 3: a failure leaves by its kind. One already named goes as it is; a database error is named
        # (_failure); anything else is a bug, and is the caller's to report
        except (door.DoorRefusal, DoorQueryFailure, rules.StatementError):
            raise
        except Exception as exc:
            failure = _failure(exc)
            if failure is None:
                raise
            _log.debug('database door: %s failed as %s (%s)', op, failure.kind, type(exc).__name__)
            # Whether the database ended the handle's transaction under this very operation (PipeConnection saw
            # the driver report none open after the failure): the handle is ended by failure already
            ended = held and self._pc.ended_by_failure
            # A statement stopped for time inside the transaction: SQLite may have rolled the whole transaction
            # back and PostgreSQL has aborted it, so the door ends it and says so. The handle is left ended by
            # failure: until a rollback, a commit or a begin acknowledges it every statement is refused, where
            # one run now would be outside the transaction and saved alone
            if failure.kind == door.KIND_TIMEOUT and (ended or self._pc.in_transaction):
                self._deadline = None
                self._pc.fail_transaction()
                failure = DoorQueryFailure(door.KIND_NOT_COMMITTED, _TIMED_OUT_IN_TRANSACTION)
            # The database refused a statement and rolled the whole transaction back with it (SQLite's INSERT OR
            # ROLLBACK, a trigger's RAISE(ROLLBACK)): its own message, and that the transaction went with it. It
            # travels as not_committed, a kind every node already reads as the end of its transaction record, so
            # the node's record and the handle's agree (no transaction open) without a new kind on the wire
            elif ended and failure.kind == door.KIND_QUERY:
                message = f'{str(failure).rstrip(".")}. {_ROLLED_BACK_BY_THE_DATABASE}'
                failure = failure.reworded(message, door.KIND_NOT_COMMITTED)
            raise failure from None
        finally:
            self._deadline = None

    def cancel(self) -> None:
        """Interrupt the running operation's statement from another thread; never raises."""
        dbapi = self._dbapi
        try:
            if dbapi is not None:
                (dbapi.cancel if self._postgres else dbapi.interrupt)()
        except Exception as exc:  # noqa: BLE001 - a connection already gone has nothing to cancel
            _log.debug('database door: cancel failed (%s)', type(exc).__name__)

    def close(self) -> None:
        """Roll back an open transaction and close the connection; idempotent, never raises."""
        self._closed = True
        try:
            self._pc.close()
            self._engine.dispose()
        except Exception as exc:  # noqa: BLE001 - the handle ends whatever its connection does
            _log.debug('database door: close failed (%s)', type(exc).__name__)

    # ---- The operations -------------------------------------------------------

    def _execute(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Run one statement: in the open transaction, or as a unit of its own."""
        statement = _statement(args, self.dialect)
        # A bare BEGIN, COMMIT or ROLLBACK is the door's own; BEGIN with modes is begin with them
        # Step 1: transaction control written as SQL. A bare BEGIN, COMMIT or ROLLBACK is the same as the begin,
        # commit or rollback operation, so the handle's record of its transaction stays right
        verb = rules.transaction_verb(statement)
        if verb is not None:
            if verb == 'begin':
                return {**_EMPTY, **self._begin({})}
            return {**_EMPTY, **self._finish(commit=verb == 'commit', as_sql=True)}
        # BEGIN ISOLATION LEVEL ... (or READ ONLY, DEFERRABLE): begin, with those modes
        opened = rules.begin_modes(statement)
        if opened is not None:
            return {**_EMPTY, **self._begin({}, opened)}
        # SET TRANSACTION ...: the modes of the transaction already open
        modes = rules.set_transaction_modes(statement)
        if modes is not None:
            if not self._pc.in_transaction:
                raise rules.StatementError(_SET_TRANSACTION)
            with self._pc.connection() as conn:
                self._send(conn, modes.sql())
            return {**_EMPTY, 'inTransaction': True}
        # Step 2: any other statement. held() keeps the connection's lock from the rules' check to the result, so no
        # other call on the handle lands in between
        params, row_mode, max_rows = _shape(args)
        with self._pc.held():
            joined = self._pc.in_transaction
            # The rules: one statement, no COMMIT inside it, no savepoint outside a transaction, and so on
            rules.refuse_statement(statement, read_path=False, in_transaction=joined)
            # In the transaction a failure leaves it open for the caller; a unit commits or rolls back whole
            with self._pc.connection() if joined else self._pc.unit() as conn:
                self._bound(conn)
                return self._collect(self._run(conn, statement.text, params), row_mode, max_rows)

    def _read(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Run one statement read-only, its work always rolled back; inside the transaction it sees its writes."""
        statement = _statement(args, self.dialect)
        # The read path's rules are stricter than execute's: nothing that writes or changes the session
        rules.refuse_statement(statement, read_path=True, in_transaction=False)
        params, row_mode, max_rows = _shape(args)
        # "generated" marks SQL a model wrote: it is never run inside the caller's open transaction (_reading)
        with self._reading(bool(_flag(args, 'generated'))) as conn:
            # "cut": a result of more rows than the cap is answered as its first rows, not refused
            cut = bool(_flag(args, 'cut'))
            return self._collect(self._run(conn, statement.text, params), row_mode, max_rows, cut)

    def _explain(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Ask the database to plan a statement: ``{valid, error}``; the database's refusal is the answer."""
        statement = _statement(args, self.dialect)
        rules.refuse_statement(statement, read_path=True, in_transaction=False)
        try:
            with self._reading(bool(_flag(args, 'generated'))) as conn:
                # Plan it and throw the plan away: all the node asked is whether the database accepts the statement
                self._run(conn, f'EXPLAIN {statement.text}', None).close()
        # These are not the statement's fault, so they are failures, never a {valid: False} answer
        except (DoorConnectFailure, pipe.GeneratedQueryInTransactionError, pipe.TransactionAbortedError):
            raise
        except Exception as exc:
            failure = _failure(exc)
            if failure is None:
                raise
            return {'valid': False, 'error': str(failure)}
        return {'valid': True, 'error': None}

    def _schema(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """The target's tables, their columns, primary keys and foreign keys; inside a transaction, as it sees them."""
        names = args.get('tables')
        if names is not None and not (isinstance(names, list) and all(isinstance(name, str) for name in names)):
            raise ValueError('"tables" must be an array of table names')
        # Read through a read-only connection: inside a transaction it sees the transaction's own uncommitted DDL
        with self._reading(False) as conn:
            found = _reflect(conn)
        if len(json.dumps(found)) > MAX_REPLY_BYTES:
            raise DoorQueryFailure(door.KIND_OVERFLOW, _TOO_LARGE)
        # Only the tables asked for; a name the database lacks is left out
        if names is None:
            return found
        return {part: {t: rows for t, rows in tables.items() if t in names} for part, tables in found.items()}

    def _begin(self, args: Dict[str, Any], modes: Optional[rules.TransactionModes] = None) -> Dict[str, Any]:
        """Open the handle's transaction, with the modes named: ``isolation``, ``readOnly``, ``deferrable``."""
        # Step 1: the modes, from the begin operation's arguments unless execute read them from a BEGIN statement
        if modes is None:
            level = rules.isolation_level(args.get('isolation'))
            modes = rules.TransactionModes(level, _flag(args, 'readOnly'), _flag(args, 'deferrable'))
        if not self._postgres and (modes.read_only or modes.deferrable):
            raise ValueError(_NO_SQLITE_MODES)
        # Step 2: open it. A second begin is refused by PipeConnection. PostgreSQL takes the modes as the
        # transaction's first statement, before any query
        with self._pc.held():
            self._pc.begin()
            if self._postgres and modes:
                with self._pc.connection() as conn:
                    self._send(conn, modes.sql())
        return {'inTransaction': self._pc.in_transaction}

    def _finish(self, *, commit: bool, as_sql: bool = False) -> Dict[str, Any]:
        """End the handle's transaction; a commit of an aborted one is rolled back and says so.

        ``as_sql`` marks an end sent as SQL through execute (``PipeConnection.finish``).
        """
        try:
            # PipeConnection commits or rolls back. A commit of a transaction an earlier statement aborted is rolled
            # back there, and refused in words, so a node is never told a discarded write succeeded
            self._pc.finish(commit=commit, as_sql=as_sql)
        except (pipe.AbortedCommitError, pipe.NoTransactionOpenError):
            raise
        except pipe.TransactionAbortedError as exc:
            raise DoorQueryFailure(door.KIND_ABORTED_COMMIT, str(exc)) from None
        except ValueError as exc:
            # The one plain ValueError finish raises: no transaction open, and work of the last may be in the database
            if type(exc) is not ValueError:
                raise
            raise DoorQueryFailure(door.KIND_NO_TRANSACTION_WORK, str(exc)) from None
        return {'inTransaction': self._pc.in_transaction}

    # The operations by name, as call() looks them up
    _OPS: Dict[str, Callable[['DatabaseBackend', Dict[str, Any]], Dict[str, Any]]] = {
        'execute': _execute,
        'read': _read,
        'explain': _explain,
        'schema': _schema,
        'begin': _begin,
        'commit': lambda self, args: self._finish(commit=True),
        'rollback': lambda self, args: self._finish(commit=False),
    }

    # ---- Running a statement --------------------------------------------------

    @contextmanager
    def _reading(self, generated: bool) -> Iterator[Connection]:
        """
        A read-only connection for a read, a plan or a reflection, its work always rolled back.

        A generated statement (a model wrote it) never joins the transaction: it is refused while one is open.
        Inside the transaction a read runs in a savepoint that is always rolled back; outside, in a read-only
        transaction of its own.
        """
        with self._pc.held():
            # Outside a transaction (a generated statement is refused inside one, by generated()): a read-only
            # transaction of its own with the time limit, both of which end when the block does
            if generated or not self._pc.in_transaction:
                with self._pc.generated() if generated else self._pc.connection() as conn:
                    with read_only_connection(conn, self.dialect, timeout=max(1, int(self._seconds))) as read_only:
                        self._dbapi = read_only.connection.dbapi_connection
                        yield read_only
            else:
                # Inside the transaction: a savepoint that is always rolled back, made read-only for the block, so the
                # read sees the transaction's writes and can change nothing
                with self._pc.discarded() as conn:
                    self._bound(conn, read_only=True)
                    try:
                        yield conn
                    finally:
                        if not self._postgres:
                            conn.exec_driver_sql('PRAGMA query_only = OFF')

    def _send(self, conn: Connection, sql: str) -> None:
        """Send one statement of the door's own."""
        # The driver's own connection is remembered so cancel(), on another thread, can interrupt this statement
        self._dbapi = conn.connection.dbapi_connection
        conn.exec_driver_sql(sql)

    def _bound(self, conn: Connection, *, read_only: bool = False) -> None:
        """Bound what follows in the connection's transaction: the time limit, and read-only where the caller reads."""
        if self._postgres:
            # SET LOCAL lasts to the end of the transaction and no longer, so nothing is left on the session
            limit = f'SET LOCAL statement_timeout = {max(1, int(self._seconds * 1000))}'
            self._send(conn, f'{limit}; SET LOCAL transaction_read_only = on' if read_only else limit)
        elif read_only:
            self._send(conn, 'PRAGMA query_only = ON')

    def _run(self, conn: Connection, sql: str, params: Optional[List[Any]]) -> Any:
        """Send the node's statement, bound only at its real ``$n`` tokens; with no values, exactly as written."""
        self._dbapi = conn.connection.dbapi_connection
        # Values go in only at the statement's real $1..$n placeholders, never by formatting the text: a $1 inside a
        # string literal or a comment stays what the node wrote
        if params and not self._postgres:
            # SQLite has no decimal, date or time type: they are bound as their exact text (ISO 8601)
            params = [_sqlite_value(value) for value in params]
        return pipe._execute_bound(conn, sql, params) if params else pipe.exec_as_written(conn, sql)

    def _collect(self, result: Any, row_mode: str, max_rows: int, cut: bool = False) -> Dict[str, Any]:
        """A result as ``{columns, rows, affectedRows}``; past ``max_rows`` or MAX_REPLY_BYTES, an ``overflow``."""
        # Step 1: a statement with no rows (an INSERT without RETURNING) answers how many rows it changed
        if not result.returns_rows:
            count = result.rowcount
            return {**_EMPTY, 'affectedRows': count if isinstance(count, int) and count >= 0 else 0}
        try:
            # Step 2: the rows, one more than the cap at most, so an overflow is seen without reading it all
            columns = list(result.keys())
            fetched = result.fetchmany(max_rows + 1)
        finally:
            result.close()
        if len(fetched) > max_rows:
            if not cut:
                raise DoorQueryFailure(door.KIND_OVERFLOW, _TOO_MANY_ROWS.format(max_rows=max_rows))
            fetched = fetched[:max_rows]
        # Step 3: each row as the node asked for it, its values as JSON can carry them (bytes, decimals, dates and
        # times become tagged values the node's side turns back)
        as_row = list if row_mode == 'array' else (lambda row: dict(zip(columns, row)))
        rows = encode_rows([as_row(row) for row in fetched])
        # Step 4: the whole body, measured as the service measures a reply, here where the statement's unit has not
        # committed yet; past the limit nothing is returned, nothing is committed and the node is told why
        body = {'columns': columns, 'rows': rows, 'affectedRows': 0}
        if door.reply_bytes(body) > MAX_REPLY_BYTES:
            raise DoorQueryFailure(door.KIND_OVERFLOW, _TOO_LARGE)
        return body

    # ---- Connecting -----------------------------------------------------------

    def _on_do_connect(self, dialect: Any, connection_record: Any, cargs: Any, cparams: Any) -> Any:
        """Open a connection; a failure leaves as a fixed sentence, never the driver's text (it names the host)."""
        try:
            return dialect.connect(*cargs, **cparams)
        except Exception as exc:
            _log.warning('database door: cannot connect to target %s (%s)', self._key, type(exc).__name__)
            raise DoorConnectFailure(_CONNECT_FAILED) from None

    def _on_connect(self, dbapi: Any, connection_record: Any) -> None:
        """Set a new connection up: SQLite's pragmas, guard and deadline; PostgreSQL's quoting checked."""
        if self._postgres:
            # psycopg2 quotes for standard_conforming_strings = on, which the statement rules read by too
            if dbapi.info.parameter_status('standard_conforming_strings') != 'on':
                dbapi.close()
                raise DoorConnectFailure(_NOT_CONFORMING)
            return
        # No implicit BEGIN from the driver; WAL, a 5 s wait on a lock, keys on
        dbapi.isolation_level = None
        cursor = dbapi.cursor()
        try:
            cursor.execute('PRAGMA journal_mode=WAL')
            cursor.execute('PRAGMA busy_timeout=5000')
            cursor.execute('PRAGMA foreign_keys=ON')
        finally:
            cursor.close()
        # Confined to its own file (no ATTACH, no VACUUM INTO), and stopped at the operation's deadline
        sqlite_guard.guard(dbapi)
        dbapi.set_progress_handler(lambda: int(self._deadline is not None and time.monotonic() > self._deadline), 5000)


__all__ = ['DEFAULT_ROWS', 'DatabaseBackend']
