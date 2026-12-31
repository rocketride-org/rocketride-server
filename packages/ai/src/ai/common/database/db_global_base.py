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

"""
Shared global (connection-level) base class for relational database nodes.

Derived classes must implement two methods that carry the only
driver-specific knowledge:

- ``_connection_params``: maps the node's effective config (the resolver's
  ``ConfigView`` for a converted node: defaults applied, short names such as
  ``host``) into a flat dict with canonical keys ``host``, ``user``,
  ``password``, ``database``, ``table``.

- ``_build_connection_url``: turns those flat params into a SQLAlchemy DSN
  string, e.g. ``mysql+pymysql://user:pass@host/db``. Only the default
  ``_open_engine`` calls it.

``_open_engine`` is where the engine is made. The default builds it on
``_build_connection_url``'s DSN. A node whose service declares a database
credential overrides it instead: PostgreSQL (``postgres``) and MySQL/MariaDB
(``mysql``, ``mariadb``) fetch their connection's fields with
``self.server.credentials(type)`` and create the engine on them, and their
``_build_connection_url`` raises :data:`NO_CONNECTION` because the run path
never calls it.

Everything else — schema reflection, type inference, table auto-creation —
is handled here and is dialect-agnostic.

Such a node holds no host, user or password of its own. A run with no
connection chosen is refused by the server before it starts
(``TASK_AUTH_REQUIRED``, "no connection chosen"); a run that reaches the node
anyway fails in its ``_open_engine``, where ``self.server.credentials(type)``
raises ``CredentialRefused`` with the server's sentence.

The IGlobal may be shared by every caller whose resolved configuration is the
same, so it holds only what that configuration determines: the engine (the DSN
and the dialect, with no connection pool behind it), the behaviour settings and
the reflected schema. A connection belongs to one pipe's instance
(``db_connection.PipeConnection``); the global opens one of its own only to
reflect the schema, and closes it when the reflection is done.

The rules the server's database door (``ai.doors.database``) applies
too live here at module level, each with the node's method as its caller, so
there is one home for each: ``format_db_error``, ``read_only_connection`` (with the
per-dialect statements), ``table_from_data`` (the insert lane's CREATE TABLE)
and ``execute_settings``.
"""

import contextlib
import os
import re
import threading

from abc import ABC, abstractmethod
from contextlib import ExitStack, contextmanager
from datetime import datetime
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Tuple

from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    Double,
    Integer,
    MetaData,
    String,
    Text,
    Table as SQLTable,
    create_engine,
    event,
    inspect,
    text,
)
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

from rocketlib import IGlobalBase, warning

from ai.common.scopes import ALL

from .db_connection import exec_as_written
from .logins import Login, login_of, read_login_of
from .sql_databases import UNREADABLE, Unreadable, databases_named

DEFAULT_MAX_EXECUTE_ROWS = 25000

#: What a node that reaches its database only through its connection raises from ``_build_connection_url``, which
#: its run path never calls (it opens its engine in its own ``_open_engine``). A run with no connection chosen is
#: refused by the server before it starts, or meets the server's refusal from ``self.server.credentials(type)``.
NO_CONNECTION = (
    'This node has no connection chosen: it reaches its database only through a connection, '
    'so choose one for it in Agent Connections'
)

# Everything a driver or SQLAlchemy appends to its primary message that can
# echo the executed statement or the values bound into it back to the caller:
#
#   * SQLAlchemy's StatementError repr ends in "[SQL: ...]" / "[parameters: ...]"
#     / "[cached since ...]" / the sqlalche.me background link.
#   * psycopg2 quotes the offending line of the statement as "LINE n: ..."
#     followed by a caret marker, and psycopg2 interpolates bind values
#     client-side, so that line can contain the parameters verbatim.
#   * PostgreSQL DETAIL/HINT/CONTEXT/QUERY/STATEMENT blocks routinely restate
#     the offending key values ("Key (email)=(a@b.com) already exists.").
#
# The primary message alone -- "no such column: foo", "duplicate key value
# violates unique constraint users_email_key" -- is what a caller needs in
# order to fix their statement, and it carries no user data.
#
# Two alternation groups, because the two kinds of marker cannot be matched
# the same way:
#
#   * The tails a library APPENDS can begin anywhere, mid-line included, so
#     they stay bare substrings.
#   * PostgreSQL's five context blocks are separate LINES of the server
#     message. As bare substrings they also fired inside an application's own
#     text: a PL/pgSQL `RAISE EXCEPTION 'Order rejected. HINT: contact
#     billing'` was cut to "Order rejected.", and a MySQL message reading
#     "Invalid QUERY: missing tenant filter" to "Invalid". So they are
#     anchored to a preceding newline. The anchor is `\n` and not `(?m)^`
#     deliberately: `^` also matches at position 0, which would make a message
#     whose first token is one of the five all-detail and degrade it to the
#     fallback constant.
_DB_ERROR_DETAIL = re.compile(
    r"""
        \[SQL:
      | \[parameters:
      | \[cached\ since
      | \[generated\ in
      | \(Background\ on\ this\ error
      | LINE\ \d+:
      | \n[ \t]*(?:DETAIL:|HINT:|CONTEXT:|QUERY:|STATEMENT:)
    """,
    re.VERBOSE,
)


# Returned when a message carries no primary sentence at all, so the caller
# always gets a non-empty string and never the statement echo.
_DB_ERROR_FALLBACK = 'Database error'

# A SQLSTATE as the standard defines it: five characters, digits and capitals.
# ODBC-backed drivers (pyodbc and friends) report `(sqlstate, message)` where
# pymysql reports `(errno, message)`, so the integer branch in
# `_format_db_error` misses them. Matched strictly so that a driver which
# merely happens to put two strings in `args` keeps the old behaviour.
_SQLSTATE = re.compile(r'\A[0-9A-Z]{5}\Z')


def _strip_statement_detail(message: str) -> str:
    """Cut a driver/SQLAlchemy message down to its primary sentence.

    Everything from the first ``_DB_ERROR_DETAIL`` marker onwards is dropped,
    because that tail is where the executed statement and its bind parameters
    live. Returns the input unchanged when there is no marker.

    When the message is nothing but detail there is no primary sentence to
    keep, so the fallback is a neutral constant rather than the first line:
    that line would be the ``[SQL: ...]`` echo this function exists to remove,
    and handing it back would defeat the whole point on the one input where it
    matters most.

    Module-level rather than a method so ``_format_db_error`` stays usable
    when it is bound onto a stub IGlobal (see tests/database/test_pipe_transactions.py).
    """
    match = _DB_ERROR_DETAIL.search(message)
    trimmed = message[: match.start()] if match else message
    trimmed = trimmed.strip()
    return trimmed or _DB_ERROR_FALLBACK


def format_db_error(exc: Exception) -> str:
    """Return the driver's own message, cut at the first statement echo.

    This string is user-facing: ``_executeRawQuery`` re-raises it as a
    ``RuntimeError`` that reaches the ``execute`` tool caller, so it must
    say what went wrong without echoing back what was run.

    Read "never the statement or its parameters" as "never the statement
    the caller sent, nor a value they bound, as a repeated block" -- the
    exact promise is spelled out under REMOVED / PASSED THROUGH below,
    because a driver's own primary sentence can still quote the token it
    stopped on, and overclaiming here is how a ClickHouse leak once
    stayed invisible.

    ``str(exc)`` is the wrong answer for a SQLAlchemy ``StatementError``:
    its repr appends ``[SQL: ...]`` and ``[parameters: ...]``, which is
    exactly the data that must stay in the server log. So each driver
    shape is unwrapped explicitly and only the primary message is kept:

    * pymysql puts ``(errno, message)`` in ``.orig.args``
      -> ``Error <code>: <message>``.
    * Drivers that carry the code on ``.code`` and the text on ``.message``
      (clickhouse-driver) are read directly -> ``Error <code>: <message>``.
      The db_clickhouse node overrides this method for ClickHouse's own text,
      whose echoes these markers do not cover.
    * psycopg2 exposes the server's primary message on ``.orig.diag``;
      its ``str()`` also carries the ``LINE n:`` echo of the statement,
      which psycopg2 has already interpolated the bind values into.
      ``diag.message_primary`` is returned WITHOUT the stripper, because
      the server has already split DETAIL / HINT / CONTEXT / QUERY /
      STATEMENT and the ``LINE n:`` echo onto ``diag`` fields of their
      own: there is no tail left in it, so a marker firing there could
      only be truncating the application's own wording.
    * ODBC-backed drivers (pyodbc and friends) report
      ``(sqlstate, message)`` where pymysql reports ``(errno, message)``,
      so a five-character SQLSTATE in ``args[0]`` is prefixed the same way
      an integer errno is -> ``Error <sqlstate>: <message>``. No node in
      this repo uses such a driver today; the branch is here so the
      generic one below cannot return the bare code.
    * sqlite3 (and anything else) puts the bare message in ``.orig.args[0]``.

    Every branch runs through ``_strip_statement_detail`` as a backstop,
    so a driver shape not enumerated here still cannot leak the tail --
    every branch except the ``diag.message_primary`` one above, which the
    server has already separated from its context blocks and which
    therefore has no tail for the stripper to find.

    What this does and does not promise, stated exactly, because the
    difference matters and is easy to overclaim:

    * REMOVED: SQLAlchemy's ``[SQL: ...]`` / ``[parameters: ...]`` /
      ``[cached since ...]`` tail, and the drivers' trailing blocks --
      psycopg2's ``LINE n:`` echo, PostgreSQL's DETAIL / HINT / CONTEXT /
      QUERY / STATEMENT *as lines of the message* (the five words are
      left alone in the middle of a sentence, where they belong to the
      application, not to the server).
    * PASSED THROUGH: the driver's own primary sentence, as the database
      wrote it. A syntax error can quote part of the statement: sqlite3
      and psycopg2 name the token they rejected, but MySQL 1064 ``near '...'
      at line N`` quotes the rest of the statement from where the parser
      stopped, up to 80 characters, so a value bound after that point can
      appear in it (pymysql and psycopg2 interpolate bind values
      client-side). It can also
      quote a value the statement merely TOUCHED rather than carried:
      PostgreSQL's ``invalid input syntax for type integer: "<value>"``
      names the offending row value for an ``INSERT ... SELECT`` or a
      ``CAST``, which may come from another table.

    That is accepted, not overlooked. The recipient holds
    ``allow_execute``, so they can already read anything the database user
    can read by writing a ``SELECT``; passing the message through does not
    widen their read access, it only tells them why their own statement
    failed. Blanking quoted tokens generically is not the answer either,
    because MySQL quotes identifiers with single quotes too ("Unknown
    column 'foo' in 'field list'"), so the redaction would delete the one
    thing the caller needs. The full exception, statement and binds
    included, stays in the server log.

    Module-level so the server's database door words a failure exactly
    as a node does; ``DatabaseGlobalBase._format_db_error`` calls it.

    Args:
        exc: The failure.

    Returns:
        The message the caller may read, never empty.
    """
    try:
        # SQLAlchemy wraps driver exceptions in DBAPIError; the original
        # driver exception lives in .orig.
        orig = getattr(exc, 'orig', None)
        if orig is None:
            orig = exc

        args = getattr(orig, 'args', ())
        is_seq = isinstance(args, (list, tuple))

        if is_seq and len(args) >= 2 and isinstance(args[0], int):
            return _strip_statement_detail(f'Error {args[0]}: {args[1]}')

        # psycopg2: diag.message_primary is the server message with the
        # LINE/DETAIL/HINT context already split off.
        diag = getattr(orig, 'diag', None)
        primary = getattr(diag, 'message_primary', None) if diag is not None else None
        if isinstance(primary, str) and primary.strip():
            code = getattr(orig, 'pgcode', None)
            primary = primary.strip()
            # Returned WITHOUT the stripper. `message_primary` is the one
            # field the server has already separated from its own context
            # blocks -- psycopg2 puts DETAIL / HINT / CONTEXT / QUERY /
            # STATEMENT and the `LINE n:` echo on `diag` fields of their
            # own -- so there is no tail here to cut, and running the
            # markers over it could only truncate an application's text
            # (`RAISE EXCEPTION 'Order rejected. HINT: contact billing'`).
            return f'Error {code}: {primary}' if isinstance(code, str) and code else primary

        # Drivers such as clickhouse-driver carry the code on `.code` and the
        # text on `.message`, not as an (int, str) pair in args, so the
        # numeric branch above misses it and args[0] alone would drop the
        # code that identifies the failure.
        code = getattr(orig, 'code', None)
        message = getattr(orig, 'message', None)
        if isinstance(code, int) and isinstance(message, str) and message.strip():
            return _strip_statement_detail(f'Error {code}: {message}')

        # ODBC-backed drivers report `(sqlstate, message)`. Without this
        # branch the generic one below returned the five-character code
        # alone -- the half of the pair a caller cannot act on.
        if (
            is_seq
            and len(args) >= 2
            and isinstance(args[0], str)
            and _SQLSTATE.match(args[0])
            and isinstance(args[1], str)
            and args[1].strip()
        ):
            return _strip_statement_detail(f'Error {args[0]}: {args[1]}')

        # sqlite3 and the generic DBAPI shape: args[0] is the message.
        if is_seq and args and isinstance(args[0], str) and args[0].strip():
            return _strip_statement_detail(args[0])

        if orig is not exc:
            return _strip_statement_detail(str(orig))
    except Exception:
        pass
    return _strip_statement_detail(str(exc))


def execute_settings(raw: Mapping[str, Any]) -> Tuple[bool, int]:
    """Read the raw-SQL gate and the row cap from a database node's configuration.

    The execute tool is opt-in: callers invoking the ``execute`` tool function bypass the LLM translation and the
    ``is_sql_safe`` gate, so the node owner must explicitly enable the capability. Strings like ``'false'`` or
    ``'0'`` must not be truthy here, so ``bool()`` is not used directly. Module-level so a node whose IGlobal is no
    ``DatabaseGlobalBase`` (rocketride_sql, on the database door) reads them the same way.

    Args:
        raw: The node's configuration (the resolver's view).

    Returns:
        ``(allow_execute, max_execute_rows)``; the cap is at least 1, and ``DEFAULT_MAX_EXECUTE_ROWS`` when unset
        or unreadable.
    """
    # Step 1: the gate, read from a boolean or its spelling as a string
    allow_execute = raw.get('allow_execute', False)
    if isinstance(allow_execute, str):
        allowed = allow_execute.strip().lower() in {'1', 'true', 'yes', 'on'}
    else:
        allowed = bool(allow_execute)
    # Step 2: the cap, never below one row
    try:
        max_rows = max(1, int(raw.get('max_execute_rows', DEFAULT_MAX_EXECUTE_ROWS)))
    except (TypeError, ValueError):
        max_rows = DEFAULT_MAX_EXECUTE_ROWS
    return allowed, max_rows


def _sqlite_driver_leaves_transactions(dbapi_connection, connection_record) -> None:
    """Stop the sqlite3 driver from beginning and committing transactions on its own.

    Args:
        dbapi_connection: The new DBAPI connection.
        connection_record: SQLAlchemy's record of it; not used.
    """
    # No implicit BEGIN before a write and no implicit COMMIT: _sqlite_begin sends the BEGIN
    dbapi_connection.isolation_level = None


def _sqlite_begin(conn: Connection) -> None:
    """Send BEGIN when SQLAlchemy begins a transaction, so a pipe's ``begin`` opens one in SQLite at once.

    Args:
        conn: The SQLAlchemy connection beginning.
    """
    # The transaction exists from here on, reads included, and every savepoint nests in it
    conn.exec_driver_sql('BEGIN')


def is_datetime_string(value: Any) -> bool:
    """Return True if the value is a string in a common date or datetime format.

    Args:
        value: The value.

    Returns:
        Whether it reads as ``%Y-%m-%d`` or ``%Y-%m-%d %H:%M:%S``.
    """
    if not isinstance(value, str):
        return False
    # Check the two most common date/datetime formats found in data exports.
    for fmt in ('%Y-%m-%d', '%Y-%m-%d %H:%M:%S'):
        try:
            datetime.strptime(value, fmt)
            return True
        except ValueError:
            pass
        except Exception as e:
            warning(f'Unexpected error while checking datetime format for value "{value}": {e}')
            return False
    return False


# Numeric column types from narrowest to widest: a column holding two of them takes the wider.
_NUMERIC_WIDENING = (Integer, BigInteger, Double)


def infer_column_type(value: Any) -> type:
    """Infer a SQLAlchemy column type from a Python value.

    Args:
        value: One value of the batch.

    Returns:
        The SQLAlchemy type class.
    """
    if value is None:
        # Null values carry no type information; default to the widest type.
        return Text

    python_type = type(value)

    if python_type is int:
        # INTEGER is 32-bit on PostgreSQL; a larger whole number (a phone number, an id) needs BIGINT.
        return Integer if -(2**31) <= value < 2**31 else BigInteger
    elif python_type is float:
        return Double
    elif python_type is bool:
        # SQL databases commonly represent booleans as integer 0/1.
        return Integer
    elif python_type in (list, dict):
        # Composite types are serialised to JSON strings before insertion.
        return Text
    elif python_type in (str, bytes):
        if isinstance(value, str):
            try:
                if is_datetime_string(value):
                    return DateTime
            except Exception as e:
                warning(f'Error detecting datetime format for value "{value}": {e}')
        return Text
    else:
        return Text


def table_from_data(
    table: str, sample_data: List[Dict[str, Any]], infer: Callable[[Any], type] = infer_column_type
) -> Optional[Tuple[SQLTable, Dict[str, Tuple[str, str]]]]:
    """Build the table an insert lane creates from its batch: the columns' types inferred from every row.

    Scans all rows to infer the broadest compatible SQLAlchemy type for each column. An auto-increment ``id``
    primary key is always prepended so the database engine has an explicit clustered index. Nothing is sent:
    ``DatabaseGlobalBase._createTableFromData`` runs the DDL on its connection, and the database door's session
    compiles it for its dialect.

    Args:
        table: The table to create.
        sample_data: The rows the column types are inferred from.
        infer: The type of one value (``DatabaseGlobalBase._inferColumnType`` for a node, which may override it).

    Returns:
        ``(the table, its data columns as {name: (type, '')})``, or None when the batch is empty or its first row
        is not an object.
    """
    if not sample_data:
        return None
    first_row = sample_data[0] if sample_data else {}
    if not isinstance(first_row, dict):
        return None

    # ------------------------------------------------------------------
    # Phase 1: infer a column type for every key in the first row,
    # then widen (or narrow) it by scanning the remaining rows.
    # ------------------------------------------------------------------
    columns = []
    for col_name, col_value in first_row.items():
        # Seed the inferred type from the first row's value.
        inferred_type = infer(col_value)
        has_complex_types = isinstance(col_value, (list, dict))
        # Text is two things here: the default for a None (no value seen yet) and a real string's type. Only the
        # default may be narrowed by a later value; once a value was seen, the column never narrows again.
        seen_value = col_value is not None
        # A whole number past 2**53 has no exact float, so it keeps an int/float column from becoming Double.
        inexact_in_float = type(col_value) is int and abs(col_value) > 2**53

        for row in sample_data[1:]:
            if not isinstance(row, dict):
                continue
            if col_name not in row or row[col_name] is None:
                # Missing / null values carry no type info; skip.
                continue

            row_value = row[col_name]
            if isinstance(row_value, (list, dict)):
                # Complex types always serialise to Text; no need to
                # scan further rows for this column.
                has_complex_types = True
                inferred_type = Text
                break

            row_type = infer(row_value)
            inexact_in_float = inexact_in_float or (type(row_value) is int and abs(row_value) > 2**53)

            # Type-widening / narrowing rules applied in priority order:
            #
            #   • Text (default from None, no value seen yet) takes the
            #     first concrete value's type.
            #   • Numbers widen Integer < BigInteger < Double, in either order.
            #   • Any concrete type + an actual string → must be Text.
            #   • Two incompatible concrete types (e.g. Integer vs
            #     DateTime) → no clean common SQL type; fall back to Text.
            #   • Text from a real value (a string, or the fallback
            #     above) stays Text whatever follows.
            if not has_complex_types:
                if not seen_value:
                    # Narrow from the null-default; may still widen to
                    # Text again on a later row.
                    inferred_type = row_type
                elif inferred_type in _NUMERIC_WIDENING and row_type in _NUMERIC_WIDENING:
                    # The wider of the two numeric types holds both.
                    inferred_type = max(inferred_type, row_type, key=_NUMERIC_WIDENING.index)
                    if inferred_type is Double and inexact_in_float:
                        # A double would round that whole number; text keeps every value exact.
                        inferred_type = Text
                elif row_type == Text and inferred_type != Text:
                    # A real string value forces the column to Text.
                    inferred_type = Text
                elif inferred_type != Text and row_type != Text and inferred_type != row_type:
                    # Incompatible concrete types — no narrower type
                    # fits both, so store as Text.
                    inferred_type = Text
                # Matching types: no change needed.
            seen_value = True

        # ------------------------------------------------------------------
        # Phase 2: finalise the Column definition.
        # For Text columns, prefer String(255) when values are short
        # enough to benefit from indexing; use TEXT otherwise.
        # ------------------------------------------------------------------
        if inferred_type == Text:
            if has_complex_types:
                # JSON-serialised complex values can be arbitrarily long.
                col = Column(col_name, Text, nullable=True)
            else:
                max_len = max(
                    (len(str(row.get(col_name, ''))) for row in sample_data if isinstance(row, dict)),
                    default=0,
                )
                col = Column(col_name, String(255) if max_len <= 255 else Text, nullable=True)
        else:
            col = Column(col_name, inferred_type(), nullable=True)

        columns.append(col)

    # ------------------------------------------------------------------
    # Phase 3: the table.  Prepend an auto-increment PK so the
    # engine always has an explicit clustered index.
    # ------------------------------------------------------------------
    pk_col = Column('id', Integer, primary_key=True, autoincrement=True)
    sql_table = SQLTable(table, MetaData(), pk_col, *columns)

    # The data columns only: the 'id' PK is auto-generated by the database and must not appear in insert value
    # mappings. Built whole, so the caller publishes it in a single assignment (see _createTableFromData)
    return sql_table, {col.name: (str(col.type), '') for col in columns}


#: Longest a generated query may run, in seconds (``read_only_connection``): a pg_sleep or a cartesian product
#: the LLM wrote must not hold a worker and the pipe's connection indefinitely.
READ_QUERY_TIMEOUT = 60


def postgres_read_only_statements(conn: Connection, timeout: int) -> Tuple[List[str], List[str]]:
    """Return the statements that make the block's PostgreSQL transaction read-only and time-limited.

    ``SET TRANSACTION READ ONLY`` opens the block's own transaction. Both settings end with it, so nothing
    needs undoing.

    Args:
        conn: The block's connection; nothing is read from it.
        timeout: The time limit in seconds.

    Returns:
        The statements to run before the query, and an empty list for after it.
    """
    # Both settings belong to the block's transaction and end with its rollback, so there is nothing to undo
    return ['SET TRANSACTION READ ONLY', f'SET LOCAL statement_timeout = {timeout * 1000}'], []


def mysql_read_only_statements(conn: Connection, timeout: int) -> Tuple[List[str], List[str]]:
    """Return the statements that make a MySQL or MariaDB session read-only and time-limited, and undo it.

    The session, not one transaction: DDL commits implicitly and would start a read-write one. The undo
    statements give back the values the session had, not the server defaults.

    Args:
        conn: The block's connection, whose session settings are read.
        timeout: The time limit in seconds.

    Returns:
        The statements to run before the query, and those to run after it.
    """
    # Step 1: the variables' names on this server
    mariadb = conn.dialect.is_mariadb
    setting, value = ('max_statement_time', timeout) if mariadb else ('max_execution_time', timeout * 1000)

    # Step 2: the read-only session and the time limit, both put back as the session had them; MariaDB before
    # 11.1 knows only the old name of the flag, 11.1 deprecated it
    old_mariadb = mariadb and conn.dialect.server_version_info < (11, 1)
    read_only = 'tx_read_only' if old_mariadb else 'transaction_read_only'
    was_read_only, was_limit = conn.exec_driver_sql(f'SELECT @@SESSION.{read_only}, @@SESSION.{setting}').one()
    begin = ['SET SESSION TRANSACTION READ ONLY', f'SET SESSION {setting} = {value}']
    end = [
        f'SET SESSION TRANSACTION READ {"ONLY" if was_read_only else "WRITE"}',
        f'SET SESSION {setting} = {was_limit}',
    ]
    return begin, end


def sqlite_read_only_statements(conn: Connection, timeout: int) -> Tuple[List[str], List[str]]:
    """Return the statements that make a SQLite connection query-only, and those that put it back as it was.

    Args:
        conn: The block's connection, whose ``query_only`` flag is read.
        timeout: Not used: SQLite gets no time limit here.

    Returns:
        The statements to run before the query, and those to run after it.
    """
    # The flag is read first, so a connection that was already query-only stays so after the block
    was_query_only = conn.exec_driver_sql('PRAGMA query_only').scalar()
    return ['PRAGMA query_only = ON'], [f'PRAGMA query_only = {"ON" if was_query_only else "OFF"}']


#: The read-only helper per dialect name, for the dialects whose helper needs nothing of a node. ClickHouse's reads
#: the user's settings profile and keeps the node's last warning, so only ``DatabaseGlobalBase`` serves it.
READ_ONLY_STATEMENTS = {
    'postgresql': postgres_read_only_statements,
    'mysql': mysql_read_only_statements,
    'mariadb': mysql_read_only_statements,
    'sqlite': sqlite_read_only_statements,
}


def restore_session(conn: Connection, end: List[str]) -> None:
    """End the block's transaction and run ``end``; discard the connection if that fails.

    Args:
        conn: The block's connection.
        end: The statements that give the session back the settings it had before the block.
    """
    try:
        conn.rollback()
        for statement in end:
            conn.exec_driver_sql(statement)
        conn.rollback()
    except Exception as e:
        # The session may still be read-only or time-limited: the pipe's next statement must not run on it, so
        # it is discarded and the pipe connects anew (PipeConnection drops an invalidated connection)
        warning(f'Could not reset a read-only database session, discarding it: {e}')
        conn.invalidate()


def restore_options(conn: Connection, saved: Dict[str, Any]) -> None:
    """Give the connection back every execution option the block changed.

    SQLAlchemy cannot remove an option, so one the block added is set back to None, which no driver reads as
    a value (clickhouse-sqlalchemy reads ``settings`` with ``.get``).

    Args:
        conn: The block's connection.
        saved: ``conn.get_execution_options()`` as it was before the block.
    """
    # Step 1: only what differs is set again, so a block that changed nothing touches nothing
    changed = {key: saved.get(key) for key, value in conn.get_execution_options().items() if saved.get(key) != value}
    if not changed:
        return
    # Step 2: an invalidated connection takes no options; it is replaced before its next use anyway
    try:
        conn.execution_options(**changed)
    except Exception as e:
        warning(f'Could not restore the execution options of a read-only database session: {e}')


@contextmanager
def read_only_connection(
    conn: Connection,
    dialect: str,
    *,
    timeout: int = READ_QUERY_TIMEOUT,
    statements: Optional[Mapping[str, Callable[[Connection, int], Tuple[List[str], List[str]]]]] = None,
) -> Iterator[Connection]:
    """Make ``conn`` refuse writes and stop a query after ``timeout`` seconds for the block, then put it back.

    ``conn`` is the pipe's own connection, with no transaction of the caller's open on it: a generated query is
    refused while one is, on every dialect (``PipeConnection.generated``). This is the database's own guarantee
    that a generated statement cannot change it; ``is_sql_safe`` is a first pass over its shape. On PostgreSQL
    it covers one statement only, see below.

    - PostgreSQL: a READ ONLY transaction (``SET TRANSACTION READ ONLY`` as its first statement) with
      ``SET LOCAL statement_timeout``; both end with the transaction, so nothing is left on the session.
      SQLAlchemy's ``postgresql_readonly`` is not used: it leaves the connection set to READ WRITE
      afterwards, also for a role whose default is read-only. Both callers run one statement and do not
      commit, so the block is one transaction. psycopg2 sends a ``;``-chain as one string: a ``COMMIT`` or
      ``ROLLBACK`` in it ends the transaction, so the statements after it can write, and a ``SET`` or
      ``set_config()`` in it lifts the time limit for the statements after it. ``is_sql_safe`` rejects
      any chain; on PostgreSQL that rule is part of the guarantee. MySQL and MariaDB (pymysql connects
      without multi-statements), ClickHouse and SQLite refuse a ``;``-chain outright.
    - MySQL and MariaDB (dialect ``mysql``, or ``mariadb`` for a ``mariadb+`` URL): a read-only session
      (``SET SESSION TRANSACTION READ ONLY``, which also refuses DDL) with ``max_execution_time``
      (``max_statement_time`` on MariaDB). ``SELECT ... INTO OUTFILE`` is not a table change and still
      runs here: ``is_sql_safe`` refuses it, and a role without the FILE privilege cannot run it.
    - ClickHouse: ``readonly=1`` and ``max_execution_time`` sent with each query; readonly=1 also refuses
      table functions such as ``url()`` and ``file()`` and stops the query from changing either setting.
      Only the settings the user's profile lets it change are sent (``_clickhouse_read_settings``). A
      profile with readonly=2, or a ``CHANGEABLE_IN_READONLY`` constraint, lets the query change the
      time limit itself, and only a MIN/MAX constraint in the profile makes the server refuse that. So
      ClickHouse parses each generated query first and the node refuses one with a ``SETTINGS`` clause
      (``DatabaseGlobalBase._generated_sql_refusal``). With readonly=2 the node may not send readonly=1,
      so table functions run when the user holds their grants.
    - SQLite: ``PRAGMA query_only``, with no time limit: a slow query runs to its end. No shipped node uses
      SQLite.

    Each dialect's helper (``mysql_read_only_statements`` and its siblings) reads what it needs from the
    session and returns the statements to run before the query and after it. A rollback then ends any
    transaction that read opened, and only after it do those statements run: MySQL and MariaDB apply a
    session's access mode from the next transaction on, so a transaction already open would run the query
    read-write, and on PostgreSQL the statements must open the query's transaction, so no rollback may
    follow them.

    The transaction is rolled back, and the session settings the block changed get back the values they
    had before it (which the server, ``init_connect`` or a role may have set, so not the defaults) before
    the pipe's next statement runs on the connection; so do the connection's execution options (ClickHouse's
    per-query settings live there). A connection whose reset fails is discarded and the pipe connects anew.
    What a rollback does not end stays on the pipe's connection until the pipe ends: a session-level lock
    that a ``SELECT`` takes (PostgreSQL ``pg_advisory_lock``, MySQL ``GET_LOCK``) and MySQL user variables
    (``@x``). Reads of server files and signals to other sessions (``pg_read_file``,
    ``pg_terminate_backend``, ``LOAD_FILE``) are reads to the database: only a role without those
    privileges stops them.

    Module-level so the server's database door runs a generated query under exactly the node's rule;
    ``DatabaseGlobalBase.read_only_connection`` calls it with the node's own helpers (ClickHouse's among them,
    which need the node's settings lookup and keep its last warning).

    Args:
        conn: The pipe's connection.
        dialect: The connection's dialect name (``conn.dialect.name``): ``postgresql``, ``mysql``, ``mariadb``,
            ``sqlite``, or one ``statements`` names.
        timeout: The time limit in seconds.
        statements: The helper per dialect name; ``READ_ONLY_STATEMENTS`` when omitted.

    Yields:
        ``conn``, read-only and time-limited.

    Raises:
        RuntimeError: The connection's dialect has no read-only mode here, so no query is run.
    """
    # Step 1: the dialect decides how the database is told to refuse writes
    read_only_statements = (READ_ONLY_STATEMENTS if statements is None else statements).get(dialect)
    if read_only_statements is None:
        raise RuntimeError(f'No read-only mode for the {dialect} dialect; the query was not run')
    with ExitStack() as cleanup:
        # Step 2: the connection lives on after the block, so the execution options a helper changes in place
        # (ClickHouse's settings) are put back; registered first, so this runs last
        cleanup.callback(restore_options, conn, conn.get_execution_options())
        begin, end = read_only_statements(conn, int(timeout))
        # Step 3: the lookup above may have opened a transaction, which would not be read-only (see the
        # docstring); then, registered before the first change, so a block that fails half-way gets its
        # session back too
        conn.rollback()
        cleanup.callback(restore_session, conn, end)
        # Step 4: the read-only, time-limited mode for the block
        for statement in begin:
            conn.exec_driver_sql(statement)
        yield conn


# Two queries whose ClickHouse EXPLAIN AST trees the check knows: one with a SETTINGS clause, one without. The
# clause sits in a subquery, which EXPLAIN AST does not apply, so readonly=1 does not refuse it
_CLICKHOUSE_CANARY = ('SELECT * FROM (SELECT 1 SETTINGS max_threads = 1)', 'SELECT 1')


def _clickhouse_tree_refusal(rows: List[str]) -> Optional[str]:
    """Return why a query whose ClickHouse ``EXPLAIN AST`` tree is ``rows`` may not run as a generated query.

    Each row is one node of the tree, indented by its depth, and starts with the node's type. A ``Set`` node
    is a ``SETTINGS`` clause, wherever it stands: after the query, in a subquery or among a table function's
    arguments. The root row counts its children: one is the query; ``INTO OUTFILE``, ``FORMAT``, a
    ``SETTINGS`` clause after them and the options of an ``EXPLAIN`` add more, and ``PARALLEL WITH`` has one
    per query it runs.

    Args:
        rows: The rows that ``EXPLAIN AST`` returned, one per node.

    Returns:
        The reason, or None when the tree holds none of these.
    """
    if not rows or not rows[0].endswith('(children 1)'):
        return 'A generated query must be one query, without INTO OUTFILE, FORMAT, PARALLEL WITH or EXPLAIN options'
    if any(row.split(maxsplit=1)[:1] == ['Set'] for row in rows):
        return 'A generated query may not have a SETTINGS clause: it could change the time limit'
    return None


class DatabaseGlobalBase(IGlobalBase, ABC):
    """Abstract base for the IGlobal layer of any relational database node."""

    # The DSN and the dialect, with no pool behind it (`_create_engine`): every connect opens a connection of the
    # caller's own, and closing it closes it
    engine: Optional[Engine] = None
    database: str = ''
    table: str = ''
    db_description: str = ''
    schema: Dict[str, Tuple[str, str]] = {}
    db_schema: Dict[str, Dict] = {}
    max_validation_attempts: int = 5
    allow_execute: bool = False
    max_execute_rows: int = DEFAULT_MAX_EXECUTE_ROWS

    # Longest a generated query may run, in seconds (`read_only_connection`); a node or a test may lower it
    READ_QUERY_TIMEOUT: int = READ_QUERY_TIMEOUT

    # The node's connection, for a node whose login is one (``_follow_connection``); None for a node that opens
    # its own DSN
    connection: Any = None

    # Whether the node may write. A node on a connection without May write logs in as its read-only user, or its
    # main user when it has none, and sets it False: every write of its own is then refused before anything is sent
    may_write: bool = True

    # The read-only login, on a connection that may write and gives one too (``_follow_connection``), and the
    # engine on it (``beginGlobal``): the node's generated queries read as that user. None otherwise, and the
    # generated queries run on ``engine``
    read_login: Optional[Login] = None
    read_engine: Optional[Engine] = None

    # ClickHouse only: the last warning about the time limit, so the same one is not written for every query
    _clickhouse_warning: Optional[str] = None

    # ClickHouse only: whether this server's EXPLAIN AST passed the canary (`_clickhouse_refusal`)
    _clickhouse_tree_known: bool = False

    # Serialises this node's schema re-reflection: `refresh_schema`'s full
    # table walk against `_insertData`'s lazy rebuild of `schema`, and either
    # of those against another copy of itself, whichever caller's pipe runs it
    # (callers of one resolved configuration share this IGlobal and its schema,
    # since the schema is the database's, not a caller's). Both writers rebind
    # `schema` and `db_schema` wholesale, and neither is read by any other
    # IGlobal, so the state this protects is exactly one node's -- hence one
    # lock per IGlobal, created in `beginGlobal`. A module-level lock covered the same races but
    # also made them cross-node: a refresh walking a wide database (no
    # statement timeout on the engine) stalled the answers lane of every DB
    # node in the engine process, which the pre-refresh_schema code never did.
    # `None` here rather than a real lock so that a global which never ran
    # `beginGlobal` fails loudly instead of silently sharing class state:
    # `EngineSqlSession._reflect_lock` turns that into a named RuntimeError
    # before either caller enters its `with`.
    reflect_lock: Optional[threading.Lock] = None

    # ------------------------------------------------------------------
    # Abstract interface — derived classes MUST implement these two methods
    # ------------------------------------------------------------------

    @abstractmethod
    def _connection_params(self, config: Dict[str, Any]) -> Dict[str, str]:
        """Map the node's stored config to a flat connection-params dict.

        Must return a dict with exactly these keys:
            host, user, password, database, table

        A node that reaches its database only through its connection has no
        host, user or password, and returns ``database`` and ``table`` alone.
        """

    def _max_validation_attempts(self, config: Dict[str, Any]) -> int:
        """Return the maximum number of EXPLAIN-validation retries for generated SQL.

        Override in a derived class to read the value from the node's config.
        The base implementation returns 5, matching the services.json default.
        """
        return 5

    def _db_description(self, config: Dict[str, Any]) -> str:
        """Return the user-provided description of the database content and purpose.

        Override in a derived class to read the value from the node's config.
        The base implementation returns an empty string.
        """
        return ''

    @abstractmethod
    def _build_connection_url(self, params: Dict[str, str]) -> str:
        """Return a SQLAlchemy DSN string for this database engine.

        ``params`` is the dict returned by ``_connection_params``.
        The password in ``params['password']`` is the raw string; URL-encoding
        should be applied here if the driver requires it.

        Example (MySQL):
            password = urllib.parse.quote_plus(params['password'])
            return f"mysql+pymysql://{params['user']}:{password}@{params['host']}/{params['database']}"

        This is the hook the default :meth:`_open_engine` uses; a node that
        overrides :meth:`_open_engine` is never asked for it. PostgreSQL and
        MySQL/MariaDB, which open their engine on the connection they fetch
        (``self.server.credentials(type)``), implement it to raise
        ``RuntimeError(NO_CONNECTION)``, because their run path never calls it.
        """

    # ------------------------------------------------------------------
    # The connection: the node's own DSN
    # ------------------------------------------------------------------

    def _open_engine(self, params: Dict[str, str], **kwargs: Any) -> Engine:
        """Return the node's engine. Like :meth:`_create_engine`, it pools nothing.

        This is the extension point for a node whose database login is a
        credential. The default opens the engine on the DSN
        :meth:`_build_connection_url` builds from the node's own config.
        PostgreSQL and MySQL/MariaDB override it: they fetch their
        connection's fields with ``self.server.credentials(type)`` and create
        the engine on them, never calling :meth:`_build_connection_url`.

        Args:
            params: The node's connection params (``_connection_params``).
            **kwargs: Further ``create_engine`` arguments, such as ``connect_args``.

        Returns:
            The engine.

        Raises:
            CredentialRefused: An override's credential fetch was refused with the server's sentence, such as
                "the node has no connection of this type in this run"; ``CredentialUnavailable``, its subclass,
                when the request could not be made.
        """
        return self._create_engine(self._build_connection_url(params), **kwargs)

    def _follow_connection(self, connection: Any, params: Dict[str, str]) -> Login:
        """Take what a node whose login is a connection's may use: its database and its login.

        The database is the one the node names, or the one its connection allows when it names none, and the
        connection must allow it; ``params['database']`` is set to it, which is what the node then reads. The
        login is the main login when the connection may write, else the read-only one, else the main one to
        read with (``may_write`` says whether it writes, ``logins.login_of``). A connection that may write and
        gives a read-only login too keeps that one for the node's generated queries (``read_login``). Called by a
        node's :meth:`_open_engine` before any engine is created.

        Args:
            connection: The node's connection (the ``Credential`` it fetched).
            params: The node's connection params (``_connection_params``).

        Returns:
            The login to open the engine with.

        Raises:
            CredentialRefused: The connection does not allow the database, allows no one database for a node
                that names none, or hands no login (code ``not_allowed``).
        """
        database = params['database'] or connection.only('database')
        connection.require('database', database)
        params['database'] = database
        login = login_of(connection)
        self.connection = connection
        self.may_write = login.may_write
        self.read_login = read_login_of(connection) if login.may_write else None
        return login

    def _engine_on(self, login: Login, params: Dict[str, str], **kwargs: Any) -> Engine:
        """Return an engine on one login of the node's connection (``self.connection``), for the read-only login.

        A node whose login is a connection's implements it, as its :meth:`_open_engine` builds its engine;
        :meth:`beginGlobal` calls it only when :meth:`_follow_connection` kept a read-only login.

        Args:
            login: The login.
            params: The node's connection params, its database set.
            **kwargs: Further ``create_engine`` arguments.

        Returns:
            The engine.
        """
        raise RuntimeError(NO_CONNECTION)

    def check_databases(self, sql: str) -> None:
        """Refuse a statement that names a database the node's connection does not allow, before it is sent.

        The node's login may read every database on its server, so a statement that names another one (a
        qualified table, ``USE``, see ``sql_databases``) is held to the connection's ``database`` list here. A
        connection that allows every database, or a node with no connection, is not checked. While the list is
        limited, a statement the node cannot read for its databases is refused. Only what the node already
        holds is read: nothing is asked of the server or the database. The database user's own grants remain
        the wall; this keeps the node to what its connection says.

        Args:
            sql: The statement about to be sent.

        Raises:
            CredentialRefused: Code ``not_allowed``: ``<connection> (<whose>) does not allow <database>``, or
                ``... does not allow a statement whose databases cannot be told``.
        """
        connection = self.connection
        held = connection.scopes.get('database') if connection is not None else ALL
        if held == ALL or (isinstance(held, (list, tuple)) and ALL in held):
            return
        try:
            named = databases_named(sql, self.engine.dialect.name)
        except Unreadable:
            raise connection.refusal(UNREADABLE) from None
        for database in named:
            connection.require('database', database)

    # ------------------------------------------------------------------
    # Validation helpers
    # ------------------------------------------------------------------

    def _format_db_error(self, exc: Exception) -> str:
        """Return the driver's own message, cut at the first statement echo (:func:`format_db_error`).

        A method so a node whose driver words its errors its own way (db_clickhouse) overrides it.

        Args:
            exc: The failure.

        Returns:
            The message the caller may read.
        """
        return format_db_error(exc)

    def validateConfig(self):
        """Quick save-time validation: probe the database with SELECT 1.

        Surfaces driver/provider error messages verbatim so the user can see
        exactly what went wrong (wrong password, unreachable host, etc.).

        The probe's engine is disposed of when the probe ends, and so are the
        certificate and key files it wrote for the driver (the paths a node
        records in ``_pem_files``), whether the probe passed or failed.
        """
        engine = None
        written = len(self.__dict__.get('_pem_files', ()))
        try:
            # Step 1: the connection params, read exactly as beginGlobal reads them
            raw = self.config
            params = self._connection_params(raw)

            # Step 2: one probe connection with a short connect timeout, on the node's DSN as
            # beginGlobal opens it; the engine pools nothing, so leaving the block closes it and nothing lingers
            # after the config dialog closes
            engine = self._open_engine(params, connect_args={'connect_timeout': 5})
            with engine.connect() as conn:
                conn.execute(text('SELECT 1'))

            # Do not reflect tables at save-time; let the runtime surface
            # table errors when the pipeline actually runs.

        except DBAPIError as e:
            warning(self._format_db_error(e))
            return
        except Exception as e:
            warning(self._format_db_error(e))
            return
        finally:
            # Step 3: the probe's engine and the files it wrote end with it; a client key is never left on disk
            if engine is not None:
                engine.dispose()
            files = self.__dict__.get('_pem_files') or []
            for path in files[written:]:
                with contextlib.suppress(OSError):
                    os.remove(path)
            del files[written:]

    def _create_engine(self, url: str, **kwargs: Any) -> Engine:
        """Return an engine for ``url`` that pools no connection.

        The engine is the node's DSN and dialect and nothing more: with ``NullPool`` every ``connect()`` opens a
        new DBAPI connection and closing that connection closes it, so each pipe owns the one it opened and none
        is shared between callers. A node whose driver needs more on its connections (db_clickhouse disconnects
        its client when one closes) extends this.

        On SQLite the transactions are SQLAlchemy's, as SQLAlchemy documents for the sqlite3 driver: left to
        itself the driver opens none until the first write, so a savepoint taken first (an insert lane's batch
        right after ``begin``) would open a transaction of its own, and releasing it would commit the batch out of
        the reach of the caller's rollback.

        Args:
            url: The SQLAlchemy DSN.
            **kwargs: Further ``create_engine`` arguments, such as ``connect_args``.

        Returns:
            The engine.
        """
        # Step 1: an engine that pools nothing
        engine = create_engine(url, poolclass=NullPool, **kwargs)
        # Step 2: on SQLite the driver's own transaction handling is off, and BEGIN goes out when SQLAlchemy begins
        if engine.dialect.name == 'sqlite':
            event.listen(engine, 'connect', _sqlite_driver_leaves_transactions)
            event.listen(engine, 'begin', _sqlite_begin)
        return engine

    # ------------------------------------------------------------------
    # Table / schema helpers
    #
    # Each takes the connection to read through: a pipe's own for its
    # insert lane, or the one the global opens to reflect the schema.
    # ------------------------------------------------------------------

    def _ddl_ends_transaction(self, conn: Connection) -> bool:
        """Return whether DDL on ``conn`` commits the transaction open on it, as MySQL and MariaDB do.

        PostgreSQL and SQLite run DDL inside the transaction (it is rolled back with it); MySQL and MariaDB
        commit the open transaction before a ``CREATE TABLE`` and start a new one after it.

        Args:
            conn: The connection the DDL would run on.

        Returns:
            True on MySQL and MariaDB.
        """
        # The dialect alone decides: every connection to one server answers the same way
        return conn.dialect.name in ('mysql', 'mariadb')

    def _tableExists(self, conn: Connection, table: str) -> bool:
        """Return True if the table exists in the connected database.

        Args:
            conn: The connection to look through.
            table: The table name.

        Returns:
            Whether the table exists; False when the lookup itself fails.
        """
        try:
            # The inspector reads through the caller's connection, inside whatever it has open
            inspector = inspect(conn)
            return table in inspector.get_table_names()
        except Exception:
            return False

    def _is_datetime_string(self, value: str) -> bool:
        """Return True if the string matches a common date or datetime format (:func:`is_datetime_string`)."""
        return is_datetime_string(value)

    def _inferColumnType(self, value: Any) -> type:
        """Infer a SQLAlchemy column type from a Python value (:func:`infer_column_type`)."""
        return infer_column_type(value)

    def _createTableFromData(
        self, conn: Connection, table: str, sample_data: List[Dict[str, Any]]
    ) -> Optional[Dict[str, Tuple[str, str]]]:
        """Create a table based on sample data structure (:func:`table_from_data`, typed by ``_inferColumnType``).

        The DDL runs on ``conn`` inside the work the caller opened, and the
        column map is RETURNED rather than published: ``IGlobal.schema`` is
        shared by every caller of this configuration, so it may only name a
        table once the work that created it has committed (``_insertData``
        publishes it then, and never a table created inside a caller's open
        transaction).

        The DDL does not check for the table first: one that exists by the time it runs (another pipe created it
        after the caller looked) fails it, so a map comes back only for a table this call created.

        The map is built whole and handed back for the caller to publish in a single assignment, for the same
        reason ``_getTableSchema`` publishes in one: the publish runs outside ``reflect_lock``, and the table
        already exists by then, so a second first-batch can be in ``_insertData`` right now. Filling
        ``IGlobal.schema`` key by key let it snapshot a truthy but incomplete map and silently drop the columns
        not yet added.

        Args:
            conn: The connection the caller opened its work on: the pipe's, or one of the node's own.
            table: The table to create.
            sample_data: The rows the column types are inferred from.

        Returns:
            The data columns as ``{name: (type, '')}``, or None when the table could not be created, an existing
            one included.
        """
        try:
            # Step 1: the table the batch's shape asks for; nothing to create for an empty or malformed batch
            built = table_from_data(table, sample_data, infer=self._inferColumnType)
            if built is None:
                return None
            sql_table, columns = built
            # Step 2: the DDL on the caller's connection, inside the work it opened
            sql_table.metadata.create_all(conn, checkfirst=False)
            return columns

        except Exception as e:
            # Not yet a failure: the insert lane looks again, and a table another pipe created meanwhile serves the
            # batch; one that still does not exist fails it with its own error, after this line's reason (R97)
            warning(f'Could not create table "{table}" ({e}); checking whether another pipe created it')
            return None

    def _getTableSchema(self, conn: Connection, table: str, *, publish: bool = True) -> Optional[List[Tuple[str, str]]]:
        """Return column (name, type) pairs, or None if the table doesn't exist.

        Publishes ``IGlobal.schema`` from what ``conn`` reads when ``publish`` is set. The callers that publish
        read committed state: the global's own reflection connection, or a pipe's connection outside any
        transaction; inside a caller's transaction ``_insertData`` reflects without publishing, so the shared map
        never names a column only one caller's open transaction can see.

        Args:
            conn: The connection to reflect through.
            table: The table name.
            publish: False to read the columns without publishing them.

        Returns:
            The columns as ``(name, type)`` pairs, or None when the table is missing or cannot be read.
        """
        try:
            inspector = inspect(conn)

            # Return None (rather than raising) when the table is absent so
            # callers can handle the missing-table case gracefully.
            if not self._tableExists(conn, table):
                return None

            columns = inspector.get_columns(table)
            schema: Dict[str, Tuple[str, str]] = {}
            for column in columns:
                col_name = column['name']
                col_type = column['type']  # renamed to avoid shadowing the 'type' builtin
                comment = column.get('comment', '')
                schema[col_name] = (str(col_type), comment)

            # Publish in a single assignment. Building into `self.schema` and
            # filling it column by column made every intermediate state visible:
            # `_insertData` reads this map to decide which columns to bind, so a
            # reader arriving mid-rebuild saw a truthy but incomplete map and
            # silently dropped the columns not yet added. Assigning at the end
            # also means a reflection that fails above leaves the previous map
            # in place instead of a half-built one. A read inside a caller's
            # transaction publishes nothing.
            if publish:
                self.schema = schema

            return [(col_name, str(col_type)) for col_name, (col_type, _comment) in schema.items()]

        except Exception as e:
            warning(f'Unable to retrieve database schema for "{table}": {e}')
            return None

    def _getDatabaseSchema(self, conn: Connection) -> Dict[str, Dict]:
        """Reflect the full database schema: columns, primary keys, and foreign keys.

        Builds a new map and returns it; the caller publishes it. Nothing here touches ``db_schema``, so a reader
        never sees a half-walked database.

        Args:
            conn: The connection to reflect through: one the global opened for the reflection alone.

        Returns:
            ``{table: {'columns': [(name, type)], 'primary_key': [...], 'foreign_keys': [...]}}``.
        """
        # Every table the connection's user can see, walked one at a time into a map of this call's own
        inspector = inspect(conn)
        db_schema: Dict[str, Dict] = {}

        for table_name in inspector.get_table_names():
            # Gather column names and their SQL types.
            columns = inspector.get_columns(table_name)
            col_list = [(column['name'], str(column['type'])) for column in columns]

            # Identify primary-key columns so callers can mark them in LLM prompts.
            pk = inspector.get_pk_constraint(table_name)
            pk_columns = pk.get('constrained_columns', []) if pk else []

            # Collect foreign-key relationships for JOIN hints in LLM context.
            fks = inspector.get_foreign_keys(table_name)
            fk_list = [
                {
                    'columns': fk['constrained_columns'],
                    'referred_table': fk['referred_table'],
                    'referred_columns': fk['referred_columns'],
                }
                for fk in fks
            ]

            db_schema[table_name] = {
                'columns': col_list,
                'primary_key': pk_columns,
                'foreign_keys': fk_list,
            }

        return db_schema

    @contextmanager
    def read_only_connection(self, conn: Connection) -> Iterator[Connection]:
        """Make ``conn`` refuse writes and stop a query after ``READ_QUERY_TIMEOUT`` for the block, then put it back.

        The rule is the module's :func:`read_only_connection`, run with this node's helpers, so a node (or a test)
        that overrides one of them, or lowers ``READ_QUERY_TIMEOUT``, is served as it asks.

        Args:
            conn: The pipe's connection, with no transaction of the caller's open on it.

        Yields:
            ``conn``, read-only and time-limited.

        Raises:
            RuntimeError: The connection's dialect has no read-only mode here, so no query is run.
        """
        statements = {
            'postgresql': self._postgres_read_only_statements,
            'mysql': self._mysql_read_only_statements,
            'mariadb': self._mysql_read_only_statements,
            'clickhouse': self._clickhouse_read_only_statements,
            'sqlite': self._sqlite_read_only_statements,
        }
        with read_only_connection(
            conn, conn.dialect.name, timeout=int(self.READ_QUERY_TIMEOUT), statements=statements
        ) as read_only:
            yield read_only

    def _postgres_read_only_statements(self, conn: Connection, timeout: int) -> Tuple[List[str], List[str]]:
        """Return the PostgreSQL read-only statements (:func:`postgres_read_only_statements`)."""
        return postgres_read_only_statements(conn, timeout)

    def _mysql_read_only_statements(self, conn: Connection, timeout: int) -> Tuple[List[str], List[str]]:
        """Return the MySQL and MariaDB read-only statements (:func:`mysql_read_only_statements`)."""
        return mysql_read_only_statements(conn, timeout)

    def _clickhouse_read_only_statements(self, conn: Connection, timeout: int) -> Tuple[List[str], List[str]]:
        """Send the read-only settings with each ClickHouse query of the block; no statements are needed.

        The settings (``_clickhouse_read_settings``) go on the connection's execution options, which SQLAlchemy
        changes in place, so the session itself is never changed; ``read_only_connection`` puts the options back
        when the block ends, because the pipe's later statements run on the same connection.

        Args:
            conn: The block's connection.
            timeout: The time limit in seconds.

        Returns:
            Two empty lists.
        """
        # The settings ride on the connection's options, which read_only_connection restores: no statement to undo
        conn.execution_options(settings=self._clickhouse_read_settings(conn, timeout))
        return [], []

    def _sqlite_read_only_statements(self, conn: Connection, timeout: int) -> Tuple[List[str], List[str]]:
        """Return the SQLite read-only statements (:func:`sqlite_read_only_statements`)."""
        return sqlite_read_only_statements(conn, timeout)

    def _restore_session(self, conn: Connection, end: List[str]) -> None:
        """End the block's transaction and run ``end`` (:func:`restore_session`)."""
        restore_session(conn, end)

    def _restore_options(self, conn: Connection, saved: Dict[str, Any]) -> None:
        """Give the connection back every execution option the block changed (:func:`restore_options`)."""
        restore_options(conn, saved)

    def _clickhouse_read_settings(self, conn: Connection, timeout: int) -> Dict[str, float]:
        """Return the per-query settings that make a ClickHouse query read-only and time-limited.

        ClickHouse refuses the whole query when it carries a setting the user may not change, so the user's
        settings are read from ``system.settings`` (every user may read it) before each block, which keeps up
        with a profile changed while the node runs, and only these are sent:

        - ``readonly=1`` when the profile allows writes. A profile with readonly 1 or 2 already refuses them,
          and readonly=2 refuses a change of ``readonly`` itself.
        - ``max_execution_time`` = ``timeout``, kept within the setting's MIN/MAX constraint (code 452
          otherwise), when the user may change it and the profile has no stricter limit. ``readonly=1``
          locks every setting (code 164) unless a ``CHANGEABLE_IN_READONLY`` constraint frees this one.

        When the limit the query runs under is none or longer than ``timeout`` (a locked setting, a MIN above
        ``timeout``), a warning says what to change in the profile; the same warning is written once.

        Args:
            conn: An open connection, used for the lookup.
            timeout: The time limit in seconds.

        Returns:
            The settings to send with the block's queries.
        """
        profile = {
            row[0]: row[1:]
            for row in conn.exec_driver_sql(
                "SELECT name, value, readonly, min, max FROM system.settings WHERE name IN ('readonly', 'max_execution_time')"
            )
        }
        settings: Dict[str, float] = {} if float(profile['readonly'][0]) else {'readonly': 1}
        value, locked, low, high = profile['max_execution_time']
        current = float(value)
        limit = min(max(float(timeout), float(low or 0)), float(high or 'inf'))
        # A stricter limit in the profile stays: ours would loosen it
        if (not current or current > limit) and not int(locked):
            settings['max_execution_time'] = int(limit) if limit.is_integer() else limit
        applied = settings.get('max_execution_time', current)
        if not applied or applied > timeout:
            runs_under = f'{applied:g} s' if applied else 'unlimited'
            message = (
                f'ClickHouse runs generated queries with max_execution_time {runs_under}, not {timeout} s: '
                "this user's settings profile does not let the node set a lower limit. Lower "
                'max_execution_time in the profile, and any MIN constraint on it, or let the user change it (a '
                'CHANGEABLE_IN_READONLY constraint when the profile has readonly=1).'
            )
            if message != self._clickhouse_warning:
                self._clickhouse_warning = message
                warning(message)
        return settings

    def _generated_sql_refusal(self, conn: Connection, query: str) -> Optional[str]:
        """Ask the database whether it reads a generated query as more than ``is_sql_safe`` lets through.

        ``is_sql_safe`` reads the text by PostgreSQL and MySQL rules. ClickHouse reads quotes, comments and
        spaces its own way, and its ``SETTINGS`` clause can lift the time limit under a profile with
        readonly=2, so ClickHouse parses the query itself (``_clickhouse_refusal``). Other databases need no
        such check, and no query is sent.

        Args:
            conn: The read-only connection the query runs on.
            query: The generated SQL.

        Returns:
            Why the query may not run, or None.
        """
        check = {'clickhouse': self._clickhouse_refusal}.get(conn.dialect.name)
        return check(conn, query) if check else None

    def _clickhouse_refusal(self, conn: Connection, query: str) -> Optional[str]:
        """Return why ClickHouse's own parse of a generated query refuses it, or None.

        ``EXPLAIN AST`` parses the query without running it and returns its tree, which
        ``_clickhouse_tree_refusal`` reads. It does apply a ``SETTINGS`` clause at the top of the query, so
        under readonly=1 the server refuses one that changes a setting with its own error. ClickHouse prints
        the tree after it applies the settings that rewrite a query (``select``, ``filter``, ``order``,
        ``sort``, ``page``), so a ``SETTINGS`` clause of only these is not in it; they cannot change the time
        limit. The first time, a canary checks that this server prints the tree the way the check reads it;
        if it does not, every query is refused.

        Args:
            conn: The read-only connection the query runs on.
            query: The generated SQL.

        Returns:
            Why the query may not run, or None.

        Raises:
            Exception: The driver's error when ClickHouse cannot parse the query.
        """
        if not self._clickhouse_tree_known:
            with_clause, without = (
                _clickhouse_tree_refusal(self._clickhouse_tree(conn, sql)) for sql in _CLICKHOUSE_CANARY
            )
            if with_clause is None or without is not None:
                warning('ClickHouse printed EXPLAIN AST in a form the node cannot read, so no generated query runs')
                return 'The node cannot read how this ClickHouse server parses a query'
            self._clickhouse_tree_known = True
        return _clickhouse_tree_refusal(self._clickhouse_tree(conn, query))

    @staticmethod
    def _clickhouse_tree(conn: Connection, query: str) -> List[str]:
        """Return the rows of ClickHouse's ``EXPLAIN AST`` for the query, one per node of its tree.

        Sent as written (``exec_as_written``), on the path that carries the block's readonly and time-limit
        settings.

        Args:
            conn: An open ClickHouse connection.
            query: The SQL to parse.

        Returns:
            The rows.
        """
        return [row[0] for row in exec_as_written(conn, f'EXPLAIN AST {query}')]

    def _validateQuery(self, conn: Connection, query: str) -> tuple[bool, str]:
        """Validate a SQL query using EXPLAIN without executing it.

        Runs ``EXPLAIN <query>`` inside ``read_only_connection``, so even a database that
        evaluated part of the query while planning it could not write.
        Returns ``(True, '')`` on success or ``(False, error_message)`` on failure.

        ``EXPLAIN`` is standard SQL supported by MySQL and PostgreSQL; both
        engines raise an exception for syntactically or semantically invalid
        queries, which is exactly the signal we need. Before it, a query the
        database's own parse refuses (``_generated_sql_refusal``) fails with
        the reason, which the LLM gets like an EXPLAIN error.

        The failure message goes through ``_format_db_error`` rather than
        ``str(e)``. This error does not stop at the retry loop: it is carried
        out through ``_buildSQLQuery`` into ``get_sql``'s ``error`` field and
        from there into ``get_data``'s, and NEITHER of those tools is gated on
        ``allow_execute`` the way ``execute`` is. ``str()`` of a SQLAlchemy
        ``StatementError`` appends ``[SQL: ...]`` / ``[parameters: ...]``, so
        the raw string handed the full ``EXPLAIN`` statement to a caller who
        was never granted raw SQL. The full exception still goes to the log.

        Args:
            conn: The pipe's connection, with no transaction of the caller's
                open on it (``PipeConnection.generated``).
            query: The generated SQL.

        Returns:
            ``(True, '')`` when the database plans it, else ``(False, message)``.
        """
        try:
            # The plan is asked for on the pipe's connection, made read-only for the one statement
            with self.read_only_connection(conn) as read_only:
                refusal = self._explain_generated(read_only, query)
            return (False, refusal) if refusal else (True, '')
        except Exception as e:
            warning(f'EXPLAIN validation failed for the generated query: {e}')
            return False, self._format_db_error(e)

    def _explain_generated(self, conn: Connection, query: str) -> Optional[str]:
        """Return why the database's own parse refuses a generated query; otherwise run ``EXPLAIN`` on it.

        Args:
            conn: The read-only connection.
            query: The generated SQL.

        Returns:
            The refusal, or None once ``EXPLAIN`` planned the query.

        Raises:
            Exception: The driver's error when the database cannot parse or plan the query.
        """
        refusal = self._generated_sql_refusal(conn, query)
        if refusal is None:
            # Sent as written, never through text(), which reads a :name inside a literal as a bind; on
            # ClickHouse through the path that carries the block's readonly and time-limit settings
            exec_as_written(conn, f'EXPLAIN {query}')
        return refusal

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def beginGlobal(self) -> None:
        """Build what the configuration determines: the settings, the engine, and the reflected schema.

        Every caller whose resolved configuration is the same shares this IGlobal, so nothing here belongs to a
        caller: the engine pools no connection, and the reflection runs on a connection opened for it and
        closed when it is done.
        """
        # One reflection lock per node. Created before anything can reflect, so
        # `refresh_schema` and `_insertData` always find a real lock here.
        self.reflect_lock = threading.Lock()

        # Resolve connection parameters via the subclass-provided mapping.
        raw = self.config
        params = self._connection_params(raw)

        # Read behavior settings from config before opening the engine so
        # they're available to the instance as soon as beginGlobal returns.
        self.max_validation_attempts = max(1, self._max_validation_attempts(raw))
        self.db_description = (self._db_description(raw) or '').strip()

        # The raw-SQL gate and the row cap, read as every database node reads them
        self.allow_execute, self.max_execute_rows = execute_settings(raw)

        self.table = params['table']

        # The engine, on the DSN the subclass builds (driver selection and any
        # URL-encoding are its own). It pools nothing: each pipe's instance
        # opens the connection it uses and closes it when the pipe ends.
        self.engine = self._open_engine(params)

        # The node's generated queries read as the connection's read-only user when it gives one beside the write
        # login; the writes, the raw statements and the reflection keep the engine above
        if self.read_login is not None:
            self.read_engine = self._engine_on(self.read_login, params)

        # The database the engine opened: the node's own, or the one its connection allows when it names none
        self.database = params['database']

        # Reflect the full database schema once at startup so LLM prompts have
        # complete context without per-query reflection overhead, on a
        # connection opened for the reflection and closed when it is done.
        with self.engine.connect() as conn:
            self.db_schema = self._getDatabaseSchema(conn)

            # Reflect the target table schema; it may not exist yet if this
            # pipeline is configured to write to a brand-new table.
            #
            # `_getTableSchema` publishes `self.schema` itself when the reflection
            # succeeds, so there is nothing to assign on that branch: rebuilding
            # the same map from the pairs it returns only blanked the reflected
            # column comment, and `_insertData`, the sole reader, indexes this map
            # by key. The missing-table branch is the one case it leaves untouched.
            missing = self._getTableSchema(conn, self.table) is None
        if missing:
            warning(
                f'Table "{self.table}" does not exist in database "{self.database}". It will be created automatically when data is received. If you prefer to create it manually, please do so before running the pipeline.'
            )
            self.schema = {}

    def endGlobal(self) -> None:
        """Dispose of the engines beginGlobal opened; a node with files of its own to remove overrides this."""
        engine, self.engine = self.engine, None
        read_engine, self.read_engine = self.read_engine, None
        for opened in (engine, read_engine):
            if opened is not None:
                opened.dispose()
