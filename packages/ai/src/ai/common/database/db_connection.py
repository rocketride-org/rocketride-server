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

"""One pipe's connection to a relational database, and the statement helpers every SQL path shares.

A database node keeps no connection pool. Each pipe's instance of the node owns one ``PipeConnection``: it
connects on the instance's first database call and is closed by the instance's ``endInstance``, which the engine
runs when the pipe ends, however it ends (closed, cancelled, failed, reaped idle). Nothing of it lives on the
node's IGlobal, which several callers may share.

Outside a transaction every unit of work is committed when it succeeds and rolled back when it fails. ``begin``
opens a transaction that lasts across tool calls on the same pipe until ``commit`` or ``rollback``; a pipe that
ends with one still open has it rolled back. The node's own work while one is open (an insert lane) joins it
(``work``, ``discarded``): it sees the transaction's uncommitted writes, and runs in a savepoint so a failure of its
own rolls back only itself. A generated query, SQL a model wrote, never runs while one is open: ``generated``
refuses it, and its plan, before anything is sent.
"""

import re
import threading
from contextlib import contextmanager
from typing import Iterator, List, Optional, Tuple

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine, NestedTransaction
from sqlalchemy.sql.elements import TextClause

from rocketlib import error, warning


# Quoted savepoint names (e.g. SAVEPOINT "Sp 1") don't match this pattern and
# fall through to execute as raw SQL, bypassing the begin_nested() recovery
# path in PipeConnection._savepoint. Acceptable: Drizzle only ever emits simple
# spN identifiers for its savepoints.
# Matched at a '$' while rewriting placeholders. Compiled once and matched in
# place (re.Pattern.match accepts a start offset) so a bulk INSERT with many
# placeholders doesn't copy the rest of the statement at every '$'.
_PLACEHOLDER_RE = re.compile(r'\$(\d+)')
_DOLLAR_TAG_RE = re.compile(r'\$([A-Za-z_][\w]*)?\$')

_SAVEPOINT_STMT = re.compile(
    # Postgres accepts RELEASE and ROLLBACK TO without the SAVEPOINT keyword;
    # both forms must route through begin_nested() rather than falling through
    # to raw execution, which would desync the savepoint stack from reality.
    r'^\s*(?:(?P<sp>savepoint)|(?P<rel>release)(?:\s+savepoint)?|(?P<rb>rollback)\s+to(?:\s+savepoint)?)'
    r'\s+(?P<name>[A-Za-z_][\w]*)\s*;?\s*$',
    re.IGNORECASE,
)

# psycopg2/psycopg3 report an aborted transaction block as status 3 (INERROR).
_TRANSACTION_STATUS_INERROR = 3

# What may stand before a statement's first keyword: whitespace, line comments, plain block comments and opening
# parentheses. A nested block comment, or MySQL's executable /*! ... */ form, is not skipped: no keyword is found
# after it, and the statement counts as one that may commit (_may_commit)
_STATEMENT_LEAD = re.compile(r'(?:\s+|--[^\n]*|/\*(?!!)(?:(?!/\*).)*?\*/|\()*', re.DOTALL)
_FIRST_WORDS = re.compile(r'([A-Za-z]+)(?:\s+([A-Za-z]+))?')

# Statements that commit nothing of an open transaction on any database the nodes reach (a ROLLBACK ends it, but
# commits nothing). Where DDL commits the open transaction (MySQL, MariaDB) so do many other statements, so there
# anything not named here counts as committing
_STAYS_IN_TRANSACTION = frozenset(
    {
        'select',
        'insert',
        'update',
        'delete',
        'replace',
        'with',
        'values',
        'table',
        'show',
        'explain',
        'describe',
        'desc',
        'do',
        'handler',
        'savepoint',
        'release',
        'rollback',
    }
)


def _rewrite_placeholders(sql: str, params: list, binds: dict) -> str:
    """Rewrite $n -> :bn outside strings, identifiers, and comments.

    Args:
        sql: The statement as the caller wrote it.
        params: The positional values ``$1..$n`` name.
        binds: Filled with ``{'b<n>': value}`` for every placeholder rewritten.

    Returns:
        The statement with each placeholder replaced by its named bind.

    Raises:
        ValueError: A placeholder names a value past the end of ``params``.
    """
    # The statement is walked once, copying each lexical run through whole
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'":  # single-quoted string ('' doubling; E'...' backslash)
            # An E prefix right before the quote switches on backslash escapes
            is_escape_string = out and out[-1] and out[-1][-1] in 'eE'
            j = i + 1
            while j < n:
                if is_escape_string and sql[j] == '\\':
                    j += 2
                    continue
                if sql[j] == "'":
                    if j + 1 < n and sql[j + 1] == "'":
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            out.append(sql[i:j])
            i = j
        elif ch == '"':  # quoted identifier ("" doubling)
            # Copied through unchanged: a $n inside a name is part of the name
            j = i + 1
            while j < n:
                if sql[j] == '"':
                    if j + 1 < n and sql[j + 1] == '"':
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            out.append(sql[i:j])
            i = j
        elif ch == '-' and sql[i : i + 2] == '--':
            # A line comment runs to the end of its line
            j = sql.find('\n', i)
            j = n if j == -1 else j
            out.append(sql[i:j])
            i = j
        elif ch == '/' and sql[i : i + 2] == '/*':  # nested block comments
            # Block comments nest on PostgreSQL, so their depth is counted
            depth, j = 1, i + 2
            while j < n and depth:
                if sql[j : j + 2] == '/*':
                    depth += 1
                    j += 2
                elif sql[j : j + 2] == '*/':
                    depth -= 1
                    j += 2
                else:
                    j += 1
            out.append(sql[i:j])
            i = j
        elif ch == '$':
            m = _PLACEHOLDER_RE.match(sql, i)
            if m:  # $<digits> is never a dollar-quote tag (tags cannot start with a digit)
                # A placeholder: bound by name, its value checked against params
                idx = int(m.group(1))
                if idx < 1 or idx > len(params):
                    raise ValueError(f'placeholder ${idx} out of range for {len(params)} param(s)')
                key = f'b{idx}'
                binds[key] = params[idx - 1]
                out.append(f':{key}')
                i = m.end()
                continue
            tag = _DOLLAR_TAG_RE.match(sql, i)
            if tag:  # dollar-quoted body — copy through to the closing tag
                delim = tag.group(0)
                end = sql.find(delim, i + len(delim))
                j = n if end == -1 else end + len(delim)
                out.append(sql[i:j])
                i = j
            else:
                out.append(ch)
                i += 1
        else:
            out.append(ch)
            i += 1
    return ''.join(out)


def to_sqlalchemy_text(sql: str, params: list | None) -> tuple[TextClause, dict]:
    """Convert Postgres-style ``$1..$n`` placeholders to SQLAlchemy binds.

    Server-side binding means we never inline/escape values into SQL — the
    client forwards parameter values and the database driver binds them.
    The rewrite is quote-aware: ``$n`` inside string literals, quoted
    identifiers, dollar-quoted bodies, and comments is left untouched, and an
    index past ``len(params)`` raises ``ValueError`` instead of corrupting.

    Args:
        sql: The statement as the caller wrote it.
        params: The positional values, or None / empty for none.

    Returns:
        The SQLAlchemy clause and its binds.
    """
    # No values: the statement goes to the driver exactly as written
    if not params:
        return text(sql), {}
    # Otherwise every placeholder becomes a named bind the driver fills in
    binds: dict = {}
    return text(_rewrite_placeholders(sql, params, binds)), binds


def shape_execute_result(result, max_rows: int, row_mode: str = 'object') -> dict | None:
    """Shape a SQLAlchemy result into ``{'rows', 'affected_rows'}`` (or None).

    ``row_mode='array'`` returns each row as a positional list (column order =
    ``result.keys()``) instead of a dict — required by ORM clients (Drizzle)
    whose result mappers key columns by position, where dict rows would
    silently collapse duplicate column names in joins.

    Args:
        result: The SQLAlchemy result of one statement.
        max_rows: The most rows a result may carry.
        row_mode: ``'object'`` or ``'array'``.

    Returns:
        The shaped result, or None when it carries more than ``max_rows`` rows.
    """
    # A result set: one row past the cap is read, so an overflow is detected without reading it all
    if result.returns_rows:
        rows = result.fetchmany(max_rows + 1)
        if len(rows) > max_rows:
            return None
        if row_mode == 'array':
            return {'rows': [list(row) for row in rows], 'affected_rows': 0}
        cols = result.keys()
        return {'rows': [dict(zip(cols, row)) for row in rows], 'affected_rows': 0}
    # A statement without rows reports what it changed; drivers that cannot tell report -1
    rc = result.rowcount
    return {'rows': [], 'affected_rows': rc if isinstance(rc, int) and rc >= 0 else 0}


#: The code a failure carries when nothing of the pipe's transaction was committed, for certain: the commit was
#: refused before COMMIT reached the database (no transaction open, the transaction already aborted), or the
#: transaction was lost with its connection before anything committed it. The engine's data path copies a string
#: ``code`` onto the error a client receives, and the SDKs end a transaction whose commit fails with it as rolled
#: back. Any other commit failure carries no code: COMMIT reached the database, and whether it was applied is
#: unknown to the caller (a connection lost before its answer came). Neither does a refusal of a transaction some
#: of whose work may have been committed before it: one in which a statement that may commit was sent
#: (``_may_commit``), or any work ran on a database without transactions (``PipeConnection.finish``)
TRANSACTION_NOT_COMMITTED = 'TRANSACTION_NOT_COMMITTED'


class TransactionNotCommittedError(RuntimeError):
    """The pipe's transaction is gone and nothing of it was committed; carries ``TRANSACTION_NOT_COMMITTED``."""

    code = TRANSACTION_NOT_COMMITTED


class TransactionLostError(RuntimeError):
    """The pipe's transaction ended without its commit, but some of its work may already be committed; no code."""


class NoTransactionOpenError(ValueError):
    """A commit or rollback found no transaction open on the pipe: nothing to commit, so nothing was committed."""

    code = TRANSACTION_NOT_COMMITTED


class TransactionAbortedError(RuntimeError):
    """A failed statement left the transaction unrecoverable: its commit, or work joining it, is refused."""


class AbortedCommitError(TransactionAbortedError, TransactionNotCommittedError):
    """A commit of a transaction an earlier statement aborted: it was rolled back instead, and nothing committed."""


class GeneratedQueryInTransactionError(ValueError):
    """A generated query, or the plan of one, was asked for while a transaction is open on the pipe."""


# What every generated-query path answers while the pipe's transaction is open: the tools, the questions lane, the
# plan and the query itself, on every database
GENERATED_QUERY_IN_TRANSACTION = (
    'A generated query cannot run inside a transaction: a transaction is open on this pipe. Run the SQL directly '
    'with the execute tool, or commit or roll back the transaction first.'
)


def _transaction_aborted(conn: Connection) -> bool:
    """True when the backend reports the open transaction as unrecoverable.

    Postgres aborts the whole transaction on any failed statement: a later
    COMMIT silently degrades to ROLLBACK and the driver raises nothing, so the
    caller would be told the write succeeded when it was discarded. Drivers that
    don't expose a transaction status (MySQL, SQLite — where a failed statement
    leaves the transaction usable and committing the rest is legitimate) report
    False and commit normally.

    Args:
        conn: The connection the transaction is open on.

    Returns:
        Whether the database already rolled the transaction back in all but name.
    """
    # Only psycopg exposes the status; any other driver has no attribute to read
    try:
        info = conn.connection.dbapi_connection.info
    except Exception:
        return False
    return getattr(info, 'transaction_status', None) == _TRANSACTION_STATUS_INERROR


def ddl_ends_transaction(conn: Connection) -> bool:
    """Return whether DDL on ``conn`` commits the transaction open on it, as MySQL and MariaDB do.

    PostgreSQL and SQLite run DDL inside the transaction (it is rolled back with it); MySQL and MariaDB commit the
    open transaction before a ``CREATE TABLE`` and start a new one after it, and many other statements there do the
    same.

    Args:
        conn: The connection the statement would run on.

    Returns:
        True on MySQL and MariaDB.
    """
    # The dialect alone decides: every connection to one server answers the same way
    return conn.dialect.name in ('mysql', 'mariadb')


def _may_commit(sql: str, conn: Connection) -> bool:
    """Return whether ``sql``, sent inside the pipe's open transaction, may commit some of the transaction's work.

    A statement the caller writes can end the database's transaction behind SQLAlchemy's back: ``COMMIT``, ``END``
    or ``PREPARE TRANSACTION`` sent as SQL on any database, and on MySQL and MariaDB every statement that commits
    implicitly (DDL, ``LOCK TABLES``, ``SET autocommit``, ``BEGIN``, a ``CALL`` whose procedure runs one). Only a
    statement known to commit nothing counts as safe: text holding more than one statement (PostgreSQL runs them
    all), or one whose first keyword cannot be read past its leading comments, counts as one that may.

    Args:
        sql: The statement as the caller wrote it.
        conn: The pipe's connection; its dialect is read only when the keyword alone does not decide.

    Returns:
        True when work of the transaction may be committed once the statement is sent.
    """
    # Step 1: a second statement in the text may be a COMMIT, wherever it stands
    body = sql.strip().rstrip(';')
    if ';' in body:
        return True
    # Step 2: the first keyword (and the one after it), past leading comments and parentheses
    words = _FIRST_WORDS.match(body, _STATEMENT_LEAD.match(body).end())
    if words is None:
        return True
    first, second = words.group(1).lower(), (words.group(2) or '').lower()
    # Step 3: a commit sent as SQL ends the transaction on every database
    if first in ('commit', 'end') or (first, second) == ('prepare', 'transaction'):
        return True
    # Step 4: where DDL commits the open transaction, so may any statement not known to commit nothing
    return first not in _STAYS_IN_TRANSACTION and ddl_ends_transaction(conn)


def _run_statement(conn: Connection, sql: str, params: list | None, row_mode: str, max_rows: int) -> dict:
    """Run one raw statement on ``conn`` and return its shaped result.

    Args:
        conn: The pipe's connection, inside whatever transaction the caller arranged.
        sql: The statement.
        params: Its positional values for ``$1..$n``.
        row_mode: ``'object'`` or ``'array'``.
        max_rows: The most rows the result may carry.

    Returns:
        ``{'rows': [...], 'affected_rows': N}``.

    Raises:
        RuntimeError: The result carries more than ``max_rows`` rows. Raised inside the caller's transaction, so a
            unit of its own rolls back and a write that overflowed (``INSERT ... RETURNING``) is not committed.
    """
    # Step 1: bind the values server-side and run the statement
    clause, binds = to_sqlalchemy_text(sql, params)
    result = conn.execute(clause, binds)
    # Step 2: an overflowing result fails the statement rather than coming back cut short
    shaped = shape_execute_result(result, max_rows, row_mode)
    if shaped is None:
        error(f'EXECUTE query exceeded max_execute_rows={max_rows}')
        raise RuntimeError(f'EXECUTE query exceeded max_execute_rows={max_rows}')
    return shaped


class PipeConnection:
    """The one database connection of one pipe's instance of a database node.

    It connects on the first call that needs the database and ``close`` ends it; the instance calls ``close`` from
    ``endInstance``, so the connection lives exactly as long as the pipe. Outside a transaction each unit of work
    (``unit``) is committed when it succeeds and rolled back when it fails. ``begin`` opens a transaction that
    lasts across tool calls on the same pipe until ``commit`` or ``rollback`` (``finish``). ``close`` issues no
    rollback of its own: SQLAlchemy's ``Connection.close`` ends a transaction still open with a rollback before
    the DBAPI connection closes, and a database ends the transaction of a session that goes away in any case.

    Every call takes the connection's lock, so tool calls that arrive on one pipe at the same time run one after
    the other, and ``close`` waits for a statement in flight to finish. ``held`` keeps the lock across several
    scopes, for work no other call may land in the middle of (an insert lane's batch).

    Work the node does for itself while a transaction is open (an insert lane's batch, and the reads it makes
    first) joins that transaction rather than waiting for it: ``work`` runs it in a savepoint released when it
    succeeds, ``discarded`` in one that is always rolled back. A failure inside either rolls back only that work, so
    the caller's earlier writes stay and, on PostgreSQL, the transaction stays usable. A generated query and its plan
    never join it: ``generated`` refuses them while a transaction is open.
    """

    def __init__(self, engine: Engine, *, transactional: bool = True) -> None:
        """Hold the engine; nothing connects until the first call that needs the database.

        Args:
            engine: The node's engine. It names the database and the dialect and holds no connection
                (``NullPool``), so connecting through it opens a connection of this pipe's own.
            transactional: Whether the database has transactions and savepoints. False for one that has none
                (ClickHouse): ``begin`` opens nothing there, so work after it is applied when it is sent and no
                savepoint is ever taken.
        """
        # The engine is the node's shared DSN and dialect; the connection below is this pipe's alone
        self._engine = engine
        self._conn: Optional[Connection] = None
        # Whether work joining a begin can take savepoints (False where the database has no transactions)
        self._transactional = transactional
        # The transaction begin opened, and the savepoints taken inside it, oldest first
        self._trans = None
        self._savepoints: List[Tuple[str, object]] = []
        # Whether work of the transaction may already be committed (a statement _may_commit names, or any work on a
        # database without transactions). Kept past the transaction's loss until the next begin or finish, so no
        # refusal that follows the loss says nothing of it was committed
        self._may_be_durable = False
        # Reentrant: execute and finish run their work through connection() while holding it
        self._lock = threading.RLock()

    @property
    def is_open(self) -> bool:
        """Whether this pipe holds a connection to the database right now."""
        return self._conn is not None

    @property
    def in_transaction(self) -> bool:
        """Whether a transaction begin opened is still open on this pipe."""
        return self._trans is not None

    @property
    def joins_transaction(self) -> bool:
        """Whether work on this pipe runs inside a database transaction now: begin opened one, on a database that has them."""
        return self._trans is not None and self._transactional

    @contextmanager
    def connection(self) -> Iterator[Connection]:
        """Yield this pipe's connection under its lock, connecting on first use.

        Outside a transaction, whatever the block's statements began implicitly (SQLAlchemy begins a transaction on
        the first statement) is rolled back when the block ends, so no read holds a transaction open between calls
        and the next unit starts clean. Inside one, the block's work stays in it.

        Yields:
            The connection.

        Raises:
            TransactionNotCommittedError: The connection was lost while a transaction was open on it; the database
                rolled the transaction back.
            TransactionLostError: The same, after a statement that may have committed some of the transaction.
        """
        with self._lock:
            # Step 1: a connection SQLAlchemy invalidated (the database went away) is no use; a transaction that was
            # open on it is gone with it, and the caller has to be told rather than handed a fresh connection
            if self._conn is not None and self._conn.invalidated:
                lost = self._trans is not None
                self._drop()
                if lost:
                    raise self._lost_error('The connection to the database was lost')
            # Step 2: connect on the first call that needs the database
            if self._conn is None:
                self._conn = self._engine.connect()
            conn = self._conn
            try:
                yield conn
            finally:
                # Step 3: outside a transaction, end what the block began implicitly so nothing is held open
                if self._trans is None:
                    self._end_implicit(conn)

    @contextmanager
    def unit(self) -> Iterator[Connection]:
        """Yield the connection for one unit of work, committed when the block ends and rolled back when it raises.

        Yields:
            The connection.

        Raises:
            RuntimeError: A transaction begin opened is open on this pipe; a unit must never commit it.
            Exception: The commit failed (a deferred constraint the database checks at commit); the connection is
                dropped and the pipe's next call connects anew.
        """
        with self.connection() as conn:
            # Step 1: work that may run while a transaction is open takes ``work``, which joins it; this keeps a
            # unit from committing the caller's transaction should a caller take the wrong one
            if self._trans is not None:
                raise RuntimeError('A transaction is open on this pipe; this work does not run inside it')
            # Step 2: the block is one transaction: rolled back when it raises, committed when it ends
            try:
                yield conn
            except BaseException:
                self._rollback_quietly(conn)
                raise
            # Step 3: a commit the database refuses leaves SQLAlchemy's transaction inactive but still on the
            # connection, which would refuse the pipe's next statement (PendingRollbackError), and on some databases
            # the transaction itself stays open; the connection goes, and the commit's own error is raised
            try:
                conn.commit()
            except BaseException:
                self._drop()
                raise

    @contextmanager
    def work(self) -> Iterator[Connection]:
        """Yield the connection for one all-or-nothing piece of work, joining the pipe's transaction when one is open.

        - No transaction: a unit of its own (``unit``), committed when the block ends, rolled back when it raises.
        - A transaction open: the block runs inside it, in a savepoint released when the block ends (its work is
          part of the transaction from then on) and rolled back when it raises, so a failure undoes only this work:
          the caller's earlier writes stay, and on PostgreSQL the transaction is usable again.
        - ``begin`` on a database without transactions: the connection as it is; every statement is applied when
          it is sent, as it would be outside.

        Yields:
            The connection.

        Raises:
            TransactionAbortedError: The open transaction was already aborted by an earlier failed statement.
            RuntimeError: The connection was lost while the work ran or its savepoint ended, and the transaction
                with it.
        """
        with self._lock:
            # Step 1: no transaction: the work is a unit of its own
            if self._trans is None:
                with self.unit() as conn:
                    yield conn
                return
            with self.connection() as conn:
                # Step 2: nothing to join on a database without transactions; the work is applied as it is sent, so
                # the transaction can no longer say none of it was committed
                if not self._transactional:
                    self._may_be_durable = True
                    yield conn
                    return
                # Step 3: inside the transaction, in a savepoint that keeps the work only if it all succeeds
                savepoint = self._join(conn)
                try:
                    yield conn
                except BaseException:
                    self._end_joined(conn, savepoint, keep=False)
                    raise
                self._end_joined(conn, savepoint, keep=True)
                # Step 4: work that succeeded on a connection that was lost meanwhile kept nothing: this call says so
                self._raise_if_lost(conn)

    @contextmanager
    def discarded(self) -> Iterator[Connection]:
        """Yield the connection for work whose effects never stay: a read, such as an insert lane's look at its table.

        - No transaction: the connection; whatever the block began implicitly is rolled back when it ends
          (``connection``).
        - A transaction open: the block runs inside it, so it sees the transaction's uncommitted writes, in a
          savepoint that is always rolled back, whether the block succeeds or fails: nothing it does stays, and a
          statement that fails leaves the transaction usable.
        - ``begin`` on a database without transactions: the connection as it is.

        Yields:
            The connection.

        Raises:
            TransactionAbortedError: The open transaction was already aborted by an earlier failed statement.
            RuntimeError: The block succeeded, but ending it lost the connection and the transaction with it (a
                session reset or a savepoint rollback that failed): its result came from a transaction the database
                no longer has.
        """
        with self._lock:
            with self.connection() as conn:
                # Step 1: outside a transaction, or on a database without them, the connection as it is
                if self._trans is None or not self._transactional:
                    yield conn
                    return
                # Step 2: inside the transaction, in a savepoint rolled back however the block ends; a block that
                # failed keeps its own error, whatever the rollback does
                savepoint = self._join(conn)
                try:
                    yield conn
                except BaseException:
                    self._end_joined(conn, savepoint, keep=False)
                    raise
                self._end_joined(conn, savepoint, keep=False)
                # Step 3: a block that succeeded fails when its cleanup lost the caller's transaction, instead of
                # returning a read of writes the database has just rolled back
                self._raise_if_lost(conn)

    @contextmanager
    def held(self) -> Iterator[None]:
        """Hold this pipe's connection across several scopes, so no other call on the pipe runs between them.

        The scopes the block opens (``work``, ``discarded``) take the same lock again, which is reentrant. A call
        from another thread (a ``begin``, a statement, a commit) waits for the block to end, so it lands before all
        of the block's work or after all of it. A block that takes the node's reflection lock takes it inside this
        one, never around it: ``refresh_schema`` holds that lock on a connection of its own and never waits for a
        pipe, so the two cannot wait on each other.

        Yields:
            Nothing: the block opens the scopes it needs.
        """
        # The lock alone: connecting and the transaction handling stay with the scopes the block opens
        with self._lock:
            yield

    @contextmanager
    def generated(self) -> Iterator[Connection]:
        """Yield the connection for a generated query or its plan; refused while a transaction is open on the pipe.

        SQL a model wrote never runs inside the caller's transaction, on any database: a transaction's statements
        have a known purpose and arrive already written, and inside one the database cannot always keep the query
        read-only (MySQL and MariaDB cannot change an open transaction's access mode). Outside one, whatever the
        block began implicitly is rolled back when it ends (``connection``), so nothing of it stays.

        Yields:
            The connection.

        Raises:
            GeneratedQueryInTransactionError: A transaction begin opened is open on this pipe; nothing is sent.
        """
        with self._lock:
            # Step 1: checked under the lock, so a begin on another thread cannot open a transaction between this
            # check and the block's first statement
            if self._trans is not None:
                raise GeneratedQueryInTransactionError(GENERATED_QUERY_IN_TRANSACTION)
            # Step 2: the connection outside any transaction; what the block begins ends with it
            with self.connection() as conn:
                yield conn

    def execute(self, sql: str, params: list | None, row_mode: str, max_rows: int) -> dict:
        """Run one raw statement: in the open transaction, or as a unit of its own when none is open.

        Args:
            sql: The statement.
            params: Its positional values for ``$1..$n``.
            row_mode: ``'object'`` or ``'array'``.
            max_rows: The most rows the result may carry.

        Returns:
            ``{'rows': [...], 'affected_rows': N}``.
        """
        with self._lock:
            # Step 1: no transaction: the statement commits when it succeeds, and rolls back when it fails or its
            # result overflows
            if self._trans is None:
                with self.unit() as conn:
                    return _run_statement(conn, sql, params, row_mode, max_rows)
            with self.connection() as conn:
                # Step 2: inside the transaction, a savepoint statement maps onto a nested transaction
                match = _SAVEPOINT_STMT.match(sql)
                if match:
                    self._savepoint(conn, match)
                    return {'rows': [], 'affected_rows': 0}
                # Step 3: a statement that may commit marks the transaction before it is sent, since MySQL commits
                # before the DDL runs even when the DDL then fails; from then on no refusal of the transaction says
                # nothing of it was committed
                if not self._transactional or _may_commit(sql, conn):
                    self._may_be_durable = True
                # Step 4: the statement runs in the transaction; a failure leaves it open for the caller
                return _run_statement(conn, sql, params, row_mode, max_rows)

    def begin(self) -> None:
        """Open a transaction on this pipe's connection; it lasts until ``finish`` or ``close``.

        Raises:
            ValueError: A transaction is already open on this pipe.
        """
        with self.connection() as conn:
            # Step 1: one transaction per pipe at a time; a nested one is a savepoint, sent through execute
            if self._trans is not None:
                raise ValueError(
                    'A transaction is already open on this pipe: commit or roll it back before beginning another'
                )
            # Step 2: connection() left nothing open after the pipe's last call, so the begin is the transaction's;
            # nothing of a new transaction can be committed yet
            self._trans = conn.begin()
            self._may_be_durable = False

    def finish(self, *, commit: bool) -> None:
        """Commit or roll back the transaction begin opened on this pipe; the pipe keeps its connection unless that fails.

        A commit that fails before COMMIT is sent says so with ``TRANSACTION_NOT_COMMITTED`` (no transaction open,
        the transaction lost with its connection, or already aborted): nothing of it was committed, for certain. The
        same refusals carry no code when some of the transaction may have been committed before it ended: a
        statement in it may have committed (``_may_commit``), or it ran work on a database without transactions;
        a "no transaction open" that follows the loss of such a transaction says so too, until the next begin. A
        failure of the COMMIT or ROLLBACK itself (the database refused it, or the connection went while it was
        answered) is raised as the database's own error, with no code: the server cannot always tell whether it was
        applied. The connection is discarded then, and the pipe's next call connects anew.

        Args:
            commit: True to commit, False to roll back.

        Raises:
            NoTransactionOpenError: No transaction is open on this pipe.
            TransactionNotCommittedError: The connection, and the transaction with it, was lost before this call.
            AbortedCommitError: ``commit`` was asked of a transaction PostgreSQL had already aborted; it has been
                rolled back.
            TransactionLostError: The transaction was lost, or none is open after such a loss, and some of it may
                have been committed.
            TransactionAbortedError: ``commit`` was asked of an aborted transaction some of which may have been
                committed; it has been rolled back.
        """
        with self._lock:
            # Step 1: checked before connecting, so a commit with nothing to commit costs no connection; after the
            # loss of a transaction some of which may be committed, the refusal says that instead, with no code
            if self._trans is None:
                if self._may_be_durable:
                    raise TransactionLostError(
                        'No transaction is open on this pipe: the last one was lost with its connection after a '
                        'statement that may have committed part of it. Check what is in the database before '
                        'repeating its work, then send begin.'
                    )
                raise NoTransactionOpenError('No transaction is open on this pipe: send begin on it first')
            with self.connection() as conn:
                # Step 2: the transaction leaves the pipe whatever happens below, and its mark with it; the caller
                # begins anew to retry
                trans, savepoints, durable = self._trans, self._savepoints, self._may_be_durable
                self._trans, self._savepoints, self._may_be_durable = None, [], False
                # Step 3: a commit PostgreSQL would silently turn into a rollback is unwound as one, then refused
                aborted = commit and _transaction_aborted(conn)
                commit = commit and not aborted
                try:
                    for _name, savepoint in reversed(savepoints):
                        if savepoint.is_active:
                            savepoint.commit() if commit else savepoint.rollback()
                    trans.commit() if commit else trans.rollback()
                except BaseException:
                    # Step 4: a COMMIT or ROLLBACK that failed (a deferred constraint refused at COMMIT) leaves
                    # SQLAlchemy's transaction inactive, so no ROLLBACK follows it, while the database may still
                    # hold the transaction open (SQLite does after a refused COMMIT); the connection goes, which ends
                    # it, as unit() does, and the database's own error is raised
                    self._drop()
                    raise
                # Step 5: the refused commit, coded only when none of the transaction can have been committed
                if aborted and durable:
                    raise TransactionAbortedError(
                        'commit refused: an earlier statement failed and aborted this transaction. It has been rolled '
                        'back, but a statement sent in it may have committed the work before that statement: check '
                        'what is in the database before repeating it. The pipe stays open: begin again to retry.'
                    )
                if aborted:
                    raise AbortedCommitError(
                        'commit refused: an earlier statement failed and aborted this transaction. '
                        'It has been rolled back; no changes were committed. The pipe stays open: begin again to retry.'
                    )

    def close(self) -> None:
        """Close this pipe's connection; a transaction still open on it is rolled back.

        Waits for a statement in flight on another thread, and never raises: it runs as the pipe ends.
        """
        # The lock makes the close wait for a call in flight instead of closing the connection under it
        with self._lock:
            self._drop()

    def _savepoint(self, conn: Connection, match: re.Match) -> None:
        """Map savepoint statements onto SQLAlchemy nested transactions.

        Raw SAVEPOINT SQL cannot recover a connection after a DBAPI error
        (SQLAlchemy raises PendingRollbackError); ``begin_nested()`` is the
        supported path. Matches Postgres semantics: RELEASE destroys the target
        and every later savepoint; ROLLBACK TO destroys later savepoints but
        KEEPS the target re-rollbackable (the rolled-back SQLAlchemy object is
        inactive, so the target is re-minted via a fresh ``begin_nested()``).

        Args:
            conn: The connection the transaction is open on.
            match: The ``_SAVEPOINT_STMT`` match of the statement.

        Raises:
            ValueError: RELEASE or ROLLBACK TO names a savepoint this transaction never took.
        """
        # Step 1: SAVEPOINT pushes a nested transaction
        name = match.group('name').lower()
        if match.group('sp'):
            self._savepoints.append((name, conn.begin_nested()))
            return
        # Step 2: RELEASE / ROLLBACK TO resolve the target and every later savepoint, newest first
        for i in range(len(self._savepoints) - 1, -1, -1):
            if self._savepoints[i][0] == name:
                is_release = bool(match.group('rel'))
                # Resolve BEFORE deleting: if a commit/rollback raises mid-unwind,
                # unresolved entries stay on the stack for finish() to clean up.
                for j in range(len(self._savepoints) - 1, i - 1, -1):
                    savepoint = self._savepoints[j][1]
                    if savepoint.is_active:
                        savepoint.commit() if is_release else savepoint.rollback()
                    del self._savepoints[j]
                # ROLLBACK TO keeps the target, so it is taken again
                if not is_release:
                    self._savepoints.append((name, conn.begin_nested()))
                return
        raise ValueError(f'unknown savepoint: {name}')

    def _join(self, conn: Connection) -> NestedTransaction:
        """Take a savepoint in the pipe's open transaction for the node's own work; caller holds the lock.

        Args:
            conn: The pipe's connection, with the transaction open on it.

        Returns:
            The savepoint.

        Raises:
            TransactionAbortedError: PostgreSQL already aborted the transaction (an earlier statement failed):
                nothing, a savepoint included, runs in it until the caller rolls it back.
        """
        # Step 1: an aborted transaction refuses every statement; the caller is told why in its own words
        if _transaction_aborted(conn):
            raise TransactionAbortedError(
                'An earlier statement failed and aborted the transaction on this pipe: roll it back (or roll back '
                'to a savepoint) before more work runs in it.'
            )
        # Step 2: a savepoint nested in the transaction, and in any savepoint the caller holds open
        return conn.begin_nested()

    def _end_joined(self, conn: Connection, savepoint: NestedTransaction, *, keep: bool) -> None:
        """Release a savepoint taken by ``_join`` to keep its work, or roll back to it and release it to undo it; caller holds the lock.

        A rollback to a savepoint leaves the savepoint in place on every database the nodes reach (PostgreSQL,
        MySQL, SQLite), and SQLAlchemy forgets it once rolled back; the node's own savepoints are released after
        the rollback, so work that joins a long transaction does not pile up one open savepoint per call. A
        savepoint the caller named (``SAVEPOINT x``) never comes here: ``_savepoint`` keeps it re-rollbackable.

        Args:
            conn: The pipe's connection.
            savepoint: The savepoint ``_join`` took.
            keep: True to release it (its work stays in the transaction), False to roll back to it.

        Raises:
            Exception: The release failed; the connection is discarded, and the transaction with it.
        """
        # Step 1: a savepoint already ended (the connection went away under it) has nothing left to end
        if not savepoint.is_active:
            return
        try:
            # Step 2: keep the work, or undo it and everything the block changed on the session's transaction,
            # then let go of the savepoint the rollback left behind (SQLAlchemy keeps its name on the handle)
            if keep:
                savepoint.commit()
            else:
                savepoint.rollback()
                if not conn.invalidated:
                    conn.dialect.do_release_savepoint(conn, savepoint._savepoint)
        except Exception as e:
            # Step 3: the transaction is in a state the pipe cannot tell: the connection goes, and the next call
            # reports the transaction lost (connection()); a release that failed fails the work it was to keep
            warning(f'Could not end a savepoint on this pipe, discarding the connection and its transaction: {e}')
            conn.invalidate()
            if keep:
                raise

    def _raise_if_lost(self, conn: Connection) -> None:
        """Fail the call whose work or cleanup lost the connection, and the pipe's transaction with it; caller holds the lock.

        The pipe's next call reports the loss as well (``connection``), and every call until a new begin says so.

        Args:
            conn: The pipe's connection.

        Raises:
            TransactionNotCommittedError: The connection was invalidated; the database rolled the transaction back.
            TransactionLostError: The same, after a statement that may have committed some of the transaction.
        """
        # An invalidated connection took the transaction with it
        if conn.invalidated:
            raise self._lost_error('The connection to the database was lost while this call ended its work')

    def _lost_error(self, cause: str) -> RuntimeError:
        """Build the error for the pipe's transaction lost with its connection; caller holds the lock.

        It carries ``TRANSACTION_NOT_COMMITTED`` only when none of the transaction can have been committed. After a
        statement that may have committed some of it, or work on a database without transactions
        (``_may_be_durable``), it says so and carries no code: the caller must look before repeating the work.

        Args:
            cause: How the transaction was lost: the start of the message.

        Returns:
            The error to raise.
        """
        # Step 1: work that may already be in the database, which a retry would repeat
        if self._may_be_durable:
            return TransactionLostError(
                f'{cause}, so the database rolled back what was still open of the transaction on this pipe. A '
                'statement sent in it may have committed the work before it (DDL on MySQL or MariaDB, a COMMIT sent '
                'as SQL, any statement on a database without transactions): check what is in the database before '
                'repeating it, then begin again.'
            )
        # Step 2: otherwise the database rolled back all of it
        return TransactionNotCommittedError(
            f'{cause}, so the database rolled back the transaction that was open on this pipe; nothing of it was '
            'committed. Begin again.'
        )

    def _end_implicit(self, conn: Connection) -> None:
        """End what a block began implicitly outside a transaction; a connection that cannot is dropped.

        Args:
            conn: The pipe's connection.
        """
        try:
            # Step 1: an invalidated connection is replaced on the next call
            if conn.invalidated:
                self._drop()
            # Step 2: a read leaves SQLAlchemy's implicit transaction open; it is rolled back
            elif conn.in_transaction():
                conn.rollback()
        except Exception as e:
            # Step 3: a connection that cannot even roll back is of no use to the pipe's next call
            warning(f'Could not end a database transaction on this pipe, discarding the connection: {e}')
            self._drop()

    def _rollback_quietly(self, conn: Connection) -> None:
        """Roll back after a failure without hiding the failure behind a second one.

        Args:
            conn: The pipe's connection.
        """
        try:
            conn.rollback()
        except Exception as e:
            # The failure being raised is what the caller needs; this one only goes to the log
            warning(f'Could not roll back after a failed database call on this pipe: {e}')

    def _drop(self) -> None:
        """Close the connection and forget the transaction; caller holds the lock. Never raises."""
        # Step 1: the pipe forgets the connection first, so a failure below cannot leave it half-held
        conn, self._conn = self._conn, None
        self._trans, self._savepoints = None, []
        if conn is None:
            return
        try:
            # Step 2: SQLAlchemy rolls back an open transaction, then NullPool closes the DBAPI connection
            conn.close()
        except Exception as e:
            # Step 3: a close that failed (a dead socket) still must not leave the DBAPI connection behind
            warning(f'Could not close the database connection of this pipe cleanly, discarding it: {e}')
            try:
                conn.invalidate()
            except Exception:
                pass
