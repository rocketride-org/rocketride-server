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

"""A pipe's SQL session through the node's database door (``self.database``): rocketride_sql's side of the seam.

The server runs every statement: the gateway holds the connection, the credential and the transaction, and
runs R10's ``PipeConnection`` on its side, so a transaction, its savepoint joins and its refusals behave as they do
on a node's own connection. This session only translates:

- **Errors.** A ``DoorQueryError`` carries R10's distinction in its ``kind``, and is raised here as R10's own
  exception (``KIND_ERRORS``), so the transaction tools answer exactly as on a customer database. A ``DoorRefused``
  (scope, authorization, a limit) becomes ``DoorRefusalError`` with the server's sentence. A transport failure is a
  database failure, as a lost connection is on a node's own. A ``DoorMemoryError`` (the server's memory for door
  results held the statement back) is never a database failure: ``busy`` and ``aborted`` are R10's, any other kind
  is raised as it came.
- **DDL and inserts.** The insert lane's ``CREATE TABLE`` and ``INSERT`` are compiled by SQLAlchemy for the door's
  ``dialect()`` with ``numeric_dollar`` placeholders and sent as text with their values; the door converts bytes,
  decimals, timestamps, dates and times both ways. On PostgreSQL each value first goes through the bind processor
  of its column's type, as SQLAlchemy ran it on the table the node reflected before the door: a JSON ``true`` the
  lane turned into ``1`` reaches a boolean column as ``True`` again.
- **The table's columns.** Read through the door from the database's own catalog (``information_schema`` and the
  column's type on PostgreSQL, ``pragma_table_info`` on SQLite), inside the open transaction when there is one, so
  the batch binds the columns the transaction sees and leaves to the database the ones it fills in itself.

Nothing is cached on the node's IGlobal: callers that share it may reach different databases (an unscoped door is
the caller's own), so the schema comes from the door each time and the gateway caches it per target.
"""

from __future__ import annotations

import json
import re
import threading
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Tuple

from rocketlib import DoorError, DoorMemoryError, DoorQueryError, DoorRefused, error, warning
from sqlalchemy import Column, MetaData, Table as SQLTable, insert
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql.base import PGDialect
from sqlalchemy.dialects.postgresql.psycopg2 import PGDialect_psycopg2
from sqlalchemy.dialects.sqlite.base import SQLiteDialect
from sqlalchemy.engine import Dialect
from sqlalchemy.schema import CreateTable
from sqlalchemy.sql import ClauseElement
from sqlalchemy.types import NullType

from ai.doors.backend import MAX_REQUEST_BYTES

from .db_connection import (
    EXECUTE_OVERFLOW,
    GENERATED_QUERY_IN_TRANSACTION,
    NO_TRANSACTION_WORK,
    TRANSACTION_ALREADY_OPEN,
    AbortedCommitError,
    GeneratedQueryInTransactionError,
    NoTransactionOpenError,
    TransactionAbortedError,
    TransactionLostError,
    TransactionNotCommittedError,
)
from .db_global_base import DEFAULT_MAX_EXECUTE_ROWS, READ_QUERY_TIMEOUT, format_db_error, table_from_data
from .sql_session import (
    DatabaseBusyError,
    DatabaseStatementError,
    DoorRefusalError,
    ResultOverflowError,
    SqlSession,
    _isDbFailure,
    contiguous_runs,
    insert_values,
)

# ============================================================================
# Constants
# ============================================================================

#: The statement timeout ``execute`` asks the door for, in seconds: the gateway's own cap for it (§7.2 Limits).
EXECUTE_TIMEOUT = 300

#: The R10 exception each ``DoorQueryError.kind`` is raised as (interface §1.1). ``generated_in_transaction`` is
#: raised with R10's own sentence; ``query``, ``timeout`` and a kind this table does not name are database failures
#: (``DatabaseStatementError``), worded by the gateway.
KIND_ERRORS: Dict[str, Callable[[str], BaseException]] = {
    'aborted': TransactionAbortedError,
    'aborted_commit': AbortedCommitError,
    'not_committed': TransactionNotCommittedError,
    'lost': TransactionLostError,
    'no_transaction': NoTransactionOpenError,
    # R10's refusal with no code: no transaction open, but work of the last one may be in the database
    'no_transaction_work': lambda message: ValueError(NO_TRANSACTION_WORK),
    'generated_in_transaction': lambda message: GeneratedQueryInTransactionError(GENERATED_QUERY_IN_TRANSACTION),
    # R10's overflow is a bare RuntimeError raised inside the unit, so its unit rolled back; the gateway did the same
    'overflow': RuntimeError,
    # The request waited out its turn and never ran: retryable, the transaction unchanged; not a database failure,
    # so the insert lane never reads it as a lost CREATE race or an undone batch
    'busy': DatabaseBusyError,
}

#: The dialects the door's targets speak, as SQLAlchemy compiles for them. The base dialect classes, so compiling
#: loads no driver; ``numeric_dollar`` writes ``$1..$n``, the door's placeholders on both (§1.4).
_COMPILERS: Dict[str, Callable[..., Dialect]] = {'postgresql': PGDialect, 'sqlite': SQLiteDialect}

#: The dialect whose bind processors prepare the insert lane's values for a PostgreSQL column: the one the node
#: reflected its table with before the door (SQLAlchemy's psycopg2 dialect), so each value is bound as it was then.
#: Only its type processors are used; nothing connects and the driver is never imported.
_PG_BINDS = PGDialect_psycopg2()

#: The most values one INSERT binds, per dialect: PostgreSQL's protocol takes 65,535, and SQLite builds before
#: 3.32 take 999. A larger run is split into several INSERTs, which the batch's unit keeps all-or-nothing.
_MAX_BIND_VALUES = {'postgresql': 32767, 'sqlite': 999}

#: The estimated bytes one INSERT's request may hold. The door refuses a request whose arguments are over
#: ``MAX_REQUEST_BYTES`` (``ai.doors.service``) and nothing of a refused request runs, so a run of rows is split by
#: bytes as well as by bind values. The estimate (``_row_bytes``) leaves out the statement's own text, so an INSERT
#: is kept to three quarters of the server's limit: when the limit changes, the split follows it.
_INSERT_TARGET_BYTES = MAX_REQUEST_BYTES * 3 // 4

#: The bytes the estimate adds for each bound value: its ``$n`` placeholder and separators in the statement, its
#: separator in the values, and the tag a ``Decimal``, a date or a time travels in.
_VALUE_WIRE_OVERHEAD = 32

#: The savepoints the insert lane takes inside the caller's open transaction: the batch's, and its CREATE's.
#: Distinct names, so they never meet a savepoint the caller named.
_BATCH_SAVEPOINT = 'rocketride_insert_batch'
_CREATE_SAVEPOINT = 'rocketride_insert_create'

#: A table's columns from the catalog, with what the insert lane needs of each: whether the database fills it in
#: itself (a default, a sequence, an identity, a generated column), whether it is in the primary key, and its
#: declared type. ``$1`` is the table's name; the schema is the connection's own, as SQLAlchemy's inspector reads
#: it. PostgreSQL's type is
#: ``format_type``'s, as SQLAlchemy's reflection reads it, with a domain read as the type it is over (reflection
#: does the same), so ``_pg_bind_processor`` finds the processor the reflected column had. No ``%`` in the text:
#: a driver with a ``%s`` paramstyle would read one as a placeholder.
_COLUMNS_SQL = {
    'postgresql': (
        'SELECT c.column_name AS name, '
        "(c.column_default IS NOT NULL OR c.is_identity = 'YES' OR c.is_generated = 'ALWAYS') AS filled, "
        'EXISTS (SELECT 1 FROM information_schema.table_constraints tc '
        'JOIN information_schema.key_column_usage k ON k.constraint_schema = tc.constraint_schema '
        'AND k.constraint_name = tc.constraint_name AND k.table_name = tc.table_name '
        "WHERE tc.constraint_type = 'PRIMARY KEY' AND tc.table_schema = c.table_schema "
        'AND tc.table_name = c.table_name AND k.column_name = c.column_name) AS pk, '
        '(SELECT format_type(COALESCE(NULLIF(t.typbasetype, 0), a.atttypid), '
        'CASE WHEN t.typbasetype <> 0 THEN t.typtypmod ELSE a.atttypmod END) '
        'FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_type t ON t.oid = a.atttypid '
        "WHERE a.attrelid = (quote_ident(c.table_schema) || '.' || quote_ident(c.table_name))::regclass "
        'AND a.attname = c.column_name) AS type '
        'FROM information_schema.columns c '
        'WHERE c.table_schema = current_schema() AND c.table_name = $1 '
        'ORDER BY c.ordinal_position'
    ),
    'sqlite': (
        'SELECT name, (dflt_value IS NOT NULL) AS filled, (pk > 0) AS pk, type FROM pragma_table_info($1) ORDER BY cid'
    ),
}


# ============================================================================
# Helpers
# ============================================================================


def _message(exc: BaseException, fallback: str) -> str:
    """Return an exception's sentence, or ``fallback`` when it carries none.

    Args:
        exc: A door error, whose first argument is its sentence.
        fallback: What to say when it is empty.

    Returns:
        The sentence.
    """
    text = str(exc).strip()
    return text or fallback


@contextmanager
def door_errors(overflow: Optional[str] = None, *, overflow_failure: bool = False) -> Iterator[None]:
    """Raise a door's failure as the node's own: R10's exception, a refusal sentence, or a database failure.

    Args:
        overflow: R10's own sentence for an ``overflow`` on this call (it names the call's row cap), raised as
            R10 raises it, a ``RuntimeError``; None keeps the gateway's words.
        overflow_failure: True raises an ``overflow`` as a failed query (``ResultOverflowError``, the gateway's
            words), for a generated query, which a database failure answers with ``{valid: false}``.

    Yields:
        Nothing: the block makes the door calls.

    Raises:
        DoorRefusalError: The server refused the operation; the message is its sentence.
        DatabaseStatementError: The database refused the statement, or the door could not reach the server.
        ResultOverflowError: With ``overflow_failure``, a result over the gateway's cap.
        DoorMemoryError: The server's memory held a statement back with a kind other than ``busy`` or
            ``aborted`` (``timeout``, ``cursor_gone``): raised as it came, never as a statement error.
        Exception: R10's exception for the ``DoorQueryError``'s kind (``KIND_ERRORS``).
    """
    try:
        yield
    except DoorRefused as e:
        raise DoorRefusalError(_message(e, 'The server refused the database operation')) from None
    except DoorMemoryError as e:
        # The server's memory for door results held the statement back: temporary, never a verdict on the statement,
        # so it is no DatabaseStatementError, which a generated query answers {valid: false} and the
        # insert lane reads as a lost CREATE race. busy and aborted keep R10's meaning (nothing ran; the node's
        # transaction is aborted and must be rolled back); any other kind is raised as it came, its class, kind and
        # words kept, so a caller that asks again on DoorMemoryError does
        if e.kind == 'busy':
            raise DatabaseBusyError(_message(e, 'Database busy')) from None
        if e.kind == 'aborted':
            raise TransactionAbortedError(_message(e, 'Database error')) from None
        raise
    except DoorQueryError as e:
        message = _message(e, 'Database error')
        kind = getattr(e, 'kind', None) or 'query'
        if kind == 'overflow' and overflow is not None:
            raise RuntimeError(overflow) from None
        if kind == 'overflow' and overflow_failure:
            raise ResultOverflowError(message) from None
        make = KIND_ERRORS.get(kind)
        raise (make(message) if make is not None else DatabaseStatementError(message)) from None
    except DoorError as e:
        # Transport: the server could not be reached, or the engine has no doors; a lost connection is a database
        # failure on a node's own connection too
        raise DatabaseStatementError(_message(e, 'The database could not be reached')) from None


def compiler(dialect: str) -> Dialect:
    """Return the SQLAlchemy dialect that compiles the door's statements for ``dialect``.

    Args:
        dialect: What the door's ``dialect()`` answered.

    Returns:
        The dialect, writing ``$1..$n`` placeholders.

    Raises:
        RuntimeError: The door named a dialect this session cannot compile for.
    """
    make = _COMPILERS.get(dialect)
    if make is None:
        raise RuntimeError(f'The database door reached a {dialect} database, which this node cannot write SQL for')
    return make(paramstyle='numeric_dollar')


def compile_statement(statement: ClauseElement, dialect: Dialect, **kwargs: Any) -> Tuple[str, list]:
    """Compile a SQLAlchemy statement to text and its positional values.

    Args:
        statement: The statement.
        dialect: A ``numeric_dollar`` dialect (``compiler``).
        **kwargs: Further ``compile`` arguments (``column_keys=[]`` for an INSERT of defaults only).

    Returns:
        ``(sql, params)``: ``$n`` names ``params[n - 1]``; a DDL statement (``CreateTable``) has none.
    """
    compiled = statement.compile(dialect=dialect, **kwargs)
    # SQLAlchemy 2.x's DDLCompiler is no SQLCompiler and has no positiontup: a DDL binds no values
    names = getattr(compiled, 'positiontup', None) or []
    return str(compiled), [compiled.params[name] for name in names]


def _wire_default(value: Any) -> str:
    """Stand in for a value JSON cannot write, at the length the door's wire carries it.

    Args:
        value: The value ``json.dumps`` could not write.

    Returns:
        For ``bytes`` (and ``bytearray``, ``memoryview``), text as long as their base64, which is how the door
        sends them; for anything else (a ``Decimal``, a date, a time) its ``str``.
    """
    if isinstance(value, (bytes, bytearray, memoryview)):
        return 'x' * (4 * ((len(value) + 2) // 3))
    return str(value)


def _row_bytes(row: Mapping[str, Any]) -> int:
    """Estimate the bytes one row adds to its INSERT's request.

    The server measures a request as the JSON of its arguments (``ai.doors.service``), written with
    ``ensure_ascii``; each value is measured the same way here, so non-ASCII text is never undercounted.

    Args:
        row: What the row binds (``insert_values``), by column.

    Returns:
        The estimated bytes: each value's JSON plus :data:`_VALUE_WIRE_OVERHEAD`.
    """
    return sum(len(json.dumps(value, default=_wire_default)) + _VALUE_WIRE_OVERHEAD for value in row.values())


def _pg_bind_processor(declared: Any) -> Optional[Callable[[Any], Any]]:
    """Return the bind processor SQLAlchemy ran for a PostgreSQL column of type ``declared``, or None.

    Before the door the node reflected its table with SQLAlchemy and inserted through it, so every value went
    through its column type's bind processor first. The ones that change a value the insert lane binds are
    Boolean's (the lane's ``1``/``0`` back to ``True``/``False``; anything else refused), JSON's and JSONB's
    (the value JSON-encoded, a ``None`` included) and ARRAY's; the rest bind the value as given. The type is read
    as SQLAlchemy's reflection reads ``format_type``: modifiers dropped, a trailing ``[]`` an array of the rest.

    Args:
        declared: The column's type from the catalog (``format_type``), or None.

    Returns:
        The processor, or None when the type has none or is no type SQLAlchemy names (an enum, an extension's
        type such as ``vector``), whose value is bound as given.
    """
    if not isinstance(declared, str) or not declared.strip():
        return None
    # Step 1: the type's name, as reflection reads it: 'numeric(10,2)[]' is an array of numeric
    name = re.sub(r'\(.*\)', '', declared).strip()
    array = name.endswith('[]')
    name = name.replace('[]', '').strip()
    make = _PG_BINDS.ischema_names.get(name)
    if make is None:
        return None
    # Step 2: its processor, under the dialect the node reflected with
    try:
        sql_type = make()
        if array:
            sql_type = ARRAY(sql_type)
        return sql_type.dialect_impl(_PG_BINDS).bind_processor(_PG_BINDS)
    except (TypeError, ImportError):
        # A type that needs arguments to build, or a range, whose processor needs psycopg2 itself; neither takes
        # a value from a JSON row, so it travels as given
        return None


def map_schema(reply: Mapping[str, Any]) -> Dict[str, Dict]:
    """Shape the door's schema like ``_getDatabaseSchema``'s, which the schema tools and the LLM prompt read.

    The door answers ``{tables: {name: [{name, type, nullable}]}, primary_key: {name: [column]},
    foreign_keys: {name: [{columns, referred_table, referred_columns}]}}``: the primary
    and foreign keys are ``_getDatabaseSchema``'s own, per table, beside ``tables``. A table a map leaves out
    has none.

    Args:
        reply: The door's ``schema()`` reply.

    Returns:
        ``{table: {'columns': [(name, type)], 'primary_key': [column], 'foreign_keys': [{columns,
        referred_table, referred_columns}]}}``.
    """
    tables = reply.get('tables') or {}
    primary = reply.get('primary_key') or {}
    foreign = reply.get('foreign_keys') or {}
    shaped: Dict[str, Dict] = {}
    for table, columns in tables.items():
        shaped[table] = {
            'columns': [(column['name'], str(column.get('type', ''))) for column in columns or []],
            'primary_key': list(primary.get(table) or []),
            'foreign_keys': [
                {
                    'columns': list(fk.get('columns') or []),
                    'referred_table': fk.get('referred_table'),
                    'referred_columns': list(fk.get('referred_columns') or []),
                }
                for fk in foreign.get(table) or []
            ],
        }
    return shaped


# ============================================================================
# The session
# ============================================================================


class DoorSqlSession(SqlSession):
    """A pipe's SQL session on a scoped database door (``self.database.scope(word)``).

    Every call takes this session's lock, so tool calls that arrive on one pipe at the same time reach the door one
    after the other, and the insert lane's batch (its table check, its CREATE and its INSERTs) is never split by
    another call on the pipe, as ``PipeConnection.held`` keeps it on a node's own connection.
    """

    def __init__(self, door: Any, *, name: str) -> None:
        """Hold the door; nothing is sent until the first call that needs the database.

        Args:
            door: The node's ``NodeDatabase``, scoped as its configuration says.
            name: What the schema tools call the database (the scope the node reaches).
        """
        self._door = door
        self._name = name
        self._lock = threading.RLock()

    # ------------------------------------------------------------------
    # SqlSession
    # ------------------------------------------------------------------

    @property
    def database(self) -> str:
        """The scope the node reaches; the door names no database."""
        return self._name

    @property
    def in_transaction(self) -> bool:
        """The door's own record of ``begin``; asking sends nothing."""
        return bool(self._door.in_transaction)

    def dialect(self) -> str:
        """Return the target's dialect: ``postgresql``, or ``sqlite`` on OSS without a broker."""
        with self._lock, door_errors():
            return self._door.dialect()

    def execute(self, sql: str, params: Optional[list], row_mode: str, max_rows: int) -> dict:
        """Run one raw statement in the door's open transaction, or as a unit of its own.

        A result over ``max_rows`` fails with R10's own words for it (``EXECUTE_OVERFLOW``), naming the cap; the
        gateway rolled its unit back, as R10 does.
        """
        with self._lock, door_errors(overflow=EXECUTE_OVERFLOW.format(max_rows=max_rows)):
            result = self._door.execute(sql, params, row_mode=row_mode, max_rows=max_rows, timeout=EXECUTE_TIMEOUT)
        return {'rows': list(result.get('rows') or []), 'affected_rows': int(result.get('affected_rows') or 0)}

    def read(self, sql: str, max_rows: Optional[int] = None) -> List[dict]:
        """Run a generated SELECT read-only and time-limited, and return its result; refused in a transaction.

        One request to the door and one reply: one statement in a read-only transaction, under the read's own
        statement timeout (``READ_QUERY_TIMEOUT``). With ``max_rows`` a longer result is answered as its first
        ``max_rows`` rows; with None the result must fit whole, within the door's row cap and one reply's size.

        The rows carry the values as the database typed them (bytes, Decimal, dates and times, json's objects,
        arrays as lists), as on the node's own connection; the tool layer sanitizes them for the model
        (``DatabaseInstanceBase._sanitize_row``).

        The gateway refuses it under the handle's lock (``generated=True``), so a ``begin`` racing the query cannot
        let it in; the door's own record is asked first under this session's lock, so nothing is sent then.

        A result the gateway will not answer (over the row cap or one reply's size) is a failed query
        (``ResultOverflowError``), which ``get_data`` answers with ``{valid: false}`` as it answers any database
        failure, never a raise.
        """
        with self._lock:
            if self._door.in_transaction:
                raise GeneratedQueryInTransactionError(GENERATED_QUERY_IN_TRANSACTION)
            # With max_rows, a longer result is answered as its first max_rows rows; without, it must fit whole
            # (one past the cap may be asked for: get_data asks limit + 1 to say a result was cut)
            limit = DEFAULT_MAX_EXECUTE_ROWS
            if max_rows is not None:
                limit = max(1, min(max_rows, DEFAULT_MAX_EXECUTE_ROWS + 1))
            with door_errors(overflow_failure=True):
                result = self._door.read(
                    sql, None, generated=True, timeout=READ_QUERY_TIMEOUT, max_rows=limit, cut=max_rows is not None
                )
        return list(result.get('rows') or [])

    def explain(self, sql: str) -> Tuple[bool, str]:
        """Ask the database to plan a generated query; refused while a transaction is open."""
        with self._lock:
            if self._door.in_transaction:
                raise GeneratedQueryInTransactionError(GENERATED_QUERY_IN_TRANSACTION)
            with door_errors():
                result = self._door.explain(sql, generated=True)
        if result.get('valid'):
            return True, ''
        return False, str(result.get('error') or 'SQL validation failed')

    def schema(self, *, refresh: bool = False) -> Dict[str, Dict]:
        """Return the target's schema, from the gateway's cache unless ``refresh`` drops it."""
        with self._lock, door_errors():
            result = self._door.schema(refresh=refresh)
        return map_schema(result or {})

    def begin(
        self, isolation: Optional[str] = None, read_only: Optional[bool] = None, deferrable: Optional[bool] = None
    ) -> None:
        """Open the door's transaction in the modes named; one past the pipe's cap is ``busy`` (``DatabaseBusyError``).

        Args:
            isolation: The isolation level the door sets in the transaction's opening.
            read_only: True for a READ ONLY transaction.
            deferrable: True for DEFERRABLE.
        """
        with self._lock:
            if self._door.in_transaction:
                raise ValueError(TRANSACTION_ALREADY_OPEN)
            modes = {'isolation': isolation, 'read_only': read_only, 'deferrable': deferrable}
            with door_errors():
                self._door.begin(**{name: value for name, value in modes.items() if value is not None})

    def finish(self, *, commit: bool) -> None:
        """Commit or roll back the door's transaction; R10's refusals arrive by their kind."""
        with self._lock, door_errors():
            if commit:
                self._door.commit()
            else:
                self._door.rollback()

    def close(self) -> None:
        """Close the door; an open transaction is rolled back by the server. Never raises."""
        with self._lock:
            try:
                self._door.close()
            except Exception as e:
                # The pipe is ending: the server closes the handle with the binding in any case
                warning(f'Could not close the database door of this pipe cleanly: {e}')

    def format_error(self, exc: BaseException) -> str:
        """The gateway already worded a door's failure; anything else is worded as a node words it."""
        if isinstance(exc, (DatabaseStatementError, DatabaseBusyError, DoorMemoryError)):
            return str(exc)
        return format_db_error(exc)

    # ------------------------------------------------------------------
    # The insert lane
    # ------------------------------------------------------------------

    def insert_rows(self, table: str, rows: List[Dict[str, Any]]) -> None:
        """Insert the batch through the door, creating the table from the batch's shape when it is missing.

        - No transaction open: a missing table is created by a statement of its own, committed by itself (as on a
          node's own connection), and the batch's INSERTs are one unit: a single statement, or several inside a
          transaction this call begins and ends.
        - A transaction open: the whole batch runs inside it, in a savepoint released when every row is in and
          rolled back to when one fails, so a failure undoes the batch alone and the caller's earlier writes stay.
          A missing table is created inside the transaction too (both of the door's dialects run DDL
          transactionally), in a savepoint of its own, so a CREATE that loses a race leaves the transaction usable.

        Args:
            table: The node's configured table.
            rows: The rows, at least one.

        Raises:
            RuntimeError: The table does not exist and could not be created, or the database refused the batch.
            TransactionAbortedError: The open transaction was already aborted, or the failed batch could not be
                undone alone and the whole transaction was rolled back; nothing of the batch stays.
        """
        with self._lock:
            # Step 1: whether the batch joins the caller's transaction, read once under the lock that keeps any
            # other call on the pipe out until the batch is done
            joined = bool(self._door.in_transaction)
            dialect = compiler(self._call(self._door.dialect))
            if joined:
                self._run(f'SAVEPOINT {_BATCH_SAVEPOINT}')
            try:
                # Step 2: the table, created from the batch's shape when it is missing, and its columns
                columns = self._ensure_table(table, rows, dialect, joined)
                statements = self._insert_statements(table, rows, columns, dialect)
                # Step 3: the INSERTs, one unit whichever way they run
                self._insert(table, statements, joined)
            except BaseException:
                if joined:
                    self._end_savepoint(_BATCH_SAVEPOINT, keep=False)
                raise
            if joined:
                self._end_savepoint(_BATCH_SAVEPOINT, keep=True)

    def _call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Make one door call, its failure raised as the node's own (``door_errors``)."""
        with door_errors():
            return fn(*args, **kwargs)

    def _run(self, sql: str, params: Optional[list] = None) -> dict:
        """Send one statement of the insert lane through the door's ``execute``."""
        return self._call(self._door.execute, sql, params, timeout=EXECUTE_TIMEOUT)

    def _end_savepoint(self, name: str, *, keep: bool) -> None:
        """Release a savepoint the lane took, or roll back to it and release it.

        The gateway's ``PipeConnection`` maps these statements onto its managed savepoints, so a rolled-back one is
        taken again in place and the release lets go of it. A failure to keep is raised, since the batch is not in
        the transaction then. A refused release or undo (answered busy, for one) would leave the work in the open
        transaction for the caller's commit to keep while the call reports it failed, so the whole transaction is
        rolled back and that is raised; a transaction the failure already ended, or a refused release after the
        undo, is only logged.

        Args:
            name: The savepoint.
            keep: True to release it, False to roll back to it first.

        Raises:
            TransactionAbortedError: The release or the undo was refused, so the whole open transaction was rolled
                back.
        """
        if keep:
            try:
                self._run(f'RELEASE SAVEPOINT {name}')
            except Exception as e:
                if not self._door.in_transaction:
                    # The failure already ended the transaction: nothing of the batch is left in it
                    raise
                # The work is still in the transaction: roll it all back (a rollback is never answered busy)
                self._rollback_quietly()
                raise TransactionAbortedError(
                    f'The insert batch could not be released ({e}), so the open transaction on this pipe was '
                    'rolled back: nothing of it was committed. Begin again.'
                ) from e
            return
        try:
            self._run(f'ROLLBACK TO SAVEPOINT {name}')
        except Exception as e:
            if not self._door.in_transaction:
                # The failure already ended the transaction: nothing of the batch is left in it
                warning(f"Could not undo the insert lane's work in the open transaction on this pipe: {e}")
                return
            # The failed work is still in the transaction: roll it all back (a rollback is never answered busy)
            self._rollback_quietly()
            raise TransactionAbortedError(
                f'The failed insert batch could not be undone alone ({e}), so the open transaction on this pipe '
                'was rolled back: nothing of it was committed. Begin again.'
            ) from e
        try:
            self._run(f'RELEASE SAVEPOINT {name}')
        except Exception as e:
            warning(f"Could not release the insert lane's savepoint in the open transaction on this pipe: {e}")

    def _columns(self, table: str, dialect: Dialect) -> Optional[List[Dict[str, Any]]]:
        """Read a table's columns from the catalog, as this pipe's transaction sees them.

        Args:
            table: The table.
            dialect: Its database's dialect.

        Returns:
            ``[{name, filled, pk, type}]`` in column order, or None when the table does not exist.
        """
        # A read, so inside an open transaction it runs in a savepoint and sees the transaction's own tables
        result = self._call(self._door.read, _COLUMNS_SQL[dialect.name], [table], max_rows=DEFAULT_MAX_EXECUTE_ROWS)
        found = list(result.get('rows') or [])
        if not found:
            return None
        columns = [
            {'name': row['name'], 'filled': bool(row['filled']), 'pk': bool(row['pk']), 'type': row.get('type')}
            for row in found
        ]
        # SQLite's rowid alias: a lone INTEGER primary key the database numbers itself, as SQLAlchemy's 'auto' rule
        # reads it on a node's own connection (`_generated_primary_keys`); PostgreSQL's catalog names its sequence
        keys = [column for column in columns if column['pk']]
        if dialect.name == 'sqlite' and len(keys) == 1 and 'INT' in str(keys[0]['type'] or '').upper():
            keys[0]['filled'] = True
        return columns

    def _ensure_table(
        self, table: str, rows: List[Dict[str, Any]], dialect: Dialect, joined: bool
    ) -> List[Dict[str, Any]]:
        """Return the table's columns, creating the table from the batch's shape first when it is missing.

        Args:
            table: The table.
            rows: The batch, whose rows decide the columns and their types.
            dialect: The database's dialect.
            joined: Whether the batch runs inside the caller's transaction.

        Returns:
            The columns (``_columns``).

        Raises:
            RuntimeError: The table does not exist and could not be created.
        """
        # Step 1: a table that exists, as this pipe sees it, needs nothing
        columns = self._columns(table, dialect)
        if columns is not None:
            return columns

        # Step 2: the CREATE the batch's shape asks for, compiled for the door's dialect. Inside the caller's
        # transaction it runs in a savepoint of its own: on PostgreSQL a CREATE that fails aborts what it ran in
        built = table_from_data(table, rows)
        if built is not None:
            ddl, _ = compile_statement(CreateTable(built[0]), dialect)
            if joined:
                self._run(f'SAVEPOINT {_CREATE_SAVEPOINT}')
            try:
                self._run(ddl)
            except Exception as e:
                if joined:
                    self._end_savepoint(_CREATE_SAVEPOINT, keep=False)
                if not _isDbFailure(e):
                    raise
                # Not yet a failure: another pipe may have created the table after this one looked
                warning(f'Could not create table "{table}" ({e}); checking whether another pipe created it')
            else:
                if joined:
                    self._end_savepoint(_CREATE_SAVEPOINT, keep=True)

        # Step 3: the table as it is now, created here or by another pipe; one that still does not exist fails
        columns = self._columns(table, dialect)
        if columns is None:
            error(f'Failed to create table "{table}". Please create it manually before running the pipeline.')
            raise RuntimeError(f'Table "{table}" does not exist and could not be created automatically.')
        return columns

    def _insert_statements(
        self, table: str, rows: List[Dict[str, Any]], columns: List[Dict[str, Any]], dialect: Dialect
    ) -> List[Tuple[str, list]]:
        """Compile the batch's INSERTs: one multi-row INSERT per run of rows sharing a key set, split to fit.

        Args:
            table: The table.
            rows: The incoming rows.
            columns: Its columns (``_columns``).
            dialect: The database's dialect.

        Returns:
            The statements and their values, in the batch's order.

        Raises:
            RuntimeError: A value its PostgreSQL column's type refuses (``Insert into "<table>" failed: ...``).
        """
        # Step 1: what each row binds, by the same rule a node's own connection applies (`insert_values`)
        names = [column['name'] for column in columns]
        db_filled = {column['name'].lower() for column in columns if column['filled']}
        pk_names = {column['name'].lower() for column in columns if column['pk']}
        mapped = insert_values(rows, names, db_filled, pk_names)
        if dialect.name == 'postgresql':
            mapped = self._bind_typed(table, mapped, columns)

        # Step 2: a table of the column names alone; the values are already what their columns take, and travel
        # as the door converts them, so the statement carries no type (and no cast)
        sql_table = SQLTable(table, MetaData(), *(Column(name, NullType()) for name in names))
        most = _MAX_BIND_VALUES.get(dialect.name, 999)
        statements: List[Tuple[str, list]] = []
        for run in contiguous_runs(mapped):
            if not run[0]:
                # Nothing to bind: every column is the database's to fill, so each row is `DEFAULT VALUES`
                statements.extend(compile_statement(insert(sql_table), dialect, column_keys=[]) for _ in run)
                continue
            # Each INSERT holds at most `per` rows (the dialect's bind values) and at most the target's bytes; a
            # row over the target by itself goes alone, and the door refuses it in words
            per = max(1, most // len(run[0]))
            start = 0
            while start < len(run):
                end, size = start, 0
                while end < len(run) and end - start < per:
                    row_size = _row_bytes(run[end])
                    if end > start and size + row_size > _INSERT_TARGET_BYTES:
                        break
                    size += row_size
                    end += 1
                statements.append(compile_statement(insert(sql_table).values(run[start:end]), dialect))
                start = end
        return statements

    def _bind_typed(
        self, table: str, rows: List[Dict[str, Any]], columns: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """Run each value through its PostgreSQL column type's bind processor, as SQLAlchemy did before the door.

        The INSERT the node sent on its own connection was built on the reflected table, so SQLAlchemy prepared
        every value for its column's type (``_pg_bind_processor``). The door's statement is plain text with
        untyped placeholders, so the same preparation is made here, and a value reaches its column as it did
        then. A value a processor refuses (``2`` for a boolean) failed that INSERT as a database failure
        (SQLAlchemy raised it wrapped as a ``StatementError``), so it fails the batch the same way here.

        Args:
            table: The table, for the message.
            rows: The mappings ``insert_values`` built.
            columns: The table's columns (``_columns``), with their types.

        Returns:
            The rows with their values prepared.

        Raises:
            RuntimeError: A value its column's type refuses (``Insert into "<table>" failed: ...``).
        """
        processors = {}
        for column in columns:
            process = _pg_bind_processor(column.get('type'))
            if process is not None:
                processors[column['name']] = process
        if not processors:
            return rows
        try:
            return [
                {name: processors[name](value) if name in processors else value for name, value in row.items()}
                for row in rows
            ]
        except Exception as e:
            # Nothing was sent: the batch fails before its first statement, worded as the insert lane words a
            # database's refusal
            error(f'Error inserting data into "{table}": {e}')
            raise RuntimeError(f'Insert into "{table}" failed: {self.format_error(e)}') from None

    def _insert(self, table: str, statements: List[Tuple[str, list]], joined: bool) -> None:
        """Send the batch's INSERTs as one unit, and word a database refusal as the insert lane does.

        Args:
            table: The table, for the message.
            statements: The INSERTs and their values.
            joined: Whether they run inside the caller's transaction (in the batch's savepoint).

        Raises:
            RuntimeError: The database refused the batch (``Insert into "<table>" failed: ...``).
            DatabaseBusyError: A statement, or the commit of the batch's own transaction, waited out its turn; the
                batch's own transaction is rolled back.
        """
        if not statements:
            return
        # Several statements outside a transaction are made one unit by a transaction of the batch's own
        own = not joined and len(statements) > 1
        try:
            if own:
                self._call(self._door.begin)
            try:
                for sql, params in statements:
                    self._run(sql, params)
            except BaseException:
                if own:
                    self._rollback_quietly()
                raise
            if own:
                try:
                    self._call(self._door.commit)
                except DatabaseBusyError:
                    # The commit waited out its turn and never ran, so the batch's transaction is still open: roll
                    # it back (a rollback is never answered busy), so the next batch begins its own
                    self._rollback_quietly()
                    raise
        except Exception as e:
            # The batch is undone (its unit, or its savepoint by the caller); the database's own sentence, never
            # the statement or its values, tells the caller why
            error(f'Error inserting data into "{table}": {e}')
            if not _isDbFailure(e):
                raise
            raise RuntimeError(f'Insert into "{table}" failed: {self.format_error(e)}') from None

    def _rollback_quietly(self) -> None:
        """Roll back the batch's own transaction after a failure, without hiding the failure behind a second one."""
        try:
            self._call(self._door.rollback)
        except Exception as e:
            warning(f"Could not roll back the insert lane's transaction on this pipe: {e}")
