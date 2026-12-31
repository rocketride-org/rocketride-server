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
Shared instance-level base class for relational database nodes.

Derived classes must implement one method:

- ``_db_display_name()``: return the human-readable database name
  (e.g. ``'MySQL'``, ``'PostgreSQL'``) used in tool descriptions.

All pipeline lane handlers (``writeQuestions``, ``writeTable``,
``writeAnswers``), query execution, and data insertion are implemented here
using SQLAlchemy abstractions that work across dialects.

The instance lives one pipe (one binding) and owns that pipe's session with
the database (``SqlSession``): made by its first database call, closed by
``endInstance`` when the pipe ends. Every database call goes through it: a
node on its own connection gets ``EngineSqlSession`` (R10's
``PipeConnection``), and a node on the database door overrides
``_openSqlSession`` to serve ``DoorSqlSession`` (rocketride_sql). A
transaction is plain tool calls on an open pipe: ``begin``, then ``execute`` as often as needed, then ``commit`` or
``rollback``; the tool calls that name the pipe all reach this one instance,
so its connection and its transaction carry from one call to the next. A
standalone tool call has a binding of its own that ends with the call, so it
runs as one committed unit and cannot ``begin``.

Nothing waits for an open transaction to end. The insert lanes run on the
pipe's connection inside it and see its uncommitted writes, each batch in a
savepoint released when the whole batch succeeds and rolled back to when it
fails, which undoes that batch's writes, and only those, as far as the
database can roll them back. A generated query, SQL the connected LLM writes
for ``get_data``, ``get_sql`` or the questions lane, is refused while a
transaction is open, on every database, before the LLM is asked and before
any statement is sent: a transaction's statements have a known purpose and
arrive already written, so they go through ``execute``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, Dict, List

import json
import threading

from rocketlib import IInstanceBase, debug, error, monitorUser, warning, tool_function
from sqlalchemy.exc import NoSuchTableError

from ai.common.schema import Answer, Question, QuestionType
from ai.common.table import Table
from ai.common.utils import parse_bool
from rocketlib.types import IInvokeLLM

from .db_connection import (
    GENERATED_QUERY_IN_TRANSACTION,
    GeneratedQueryInTransactionError,
    sanitize_row,
    sanitize_value,
)
from .db_global_base import DEFAULT_MAX_EXECUTE_ROWS, DatabaseGlobalBase
from .logins import write_refused
from .sql_safety import is_sql_safe
from .sql_session import (
    DatabaseStatementError,
    DoorRefusalError,
    EngineSqlSession,
    ResultOverflowError,
    SqlSession,
    _isDbFailure,
)


def _format_table(table_info: dict) -> dict:
    """Render one reflected table into the per-table shape both schema tools return.

    ``get_schema`` and ``refresh_schema`` both promise callers "the same shape",
    and the tool descriptions an LLM chooses between say so, so the rendering
    lives in one place: a key added for one tool is a key both tools emit.

    Takes an entry of ``IGlobal.db_schema`` (``columns`` as ``(name, type)``
    pairs, plus ``primary_key`` and ``foreign_keys`` lists) and returns
    ``{'columns': [{'column': ..., 'type': ...}, ...]}``. ``primary_key`` and
    ``foreign_keys`` are added only when non-empty, so a table without either
    does not carry an empty list into the tool response.
    """
    result = {'columns': [{'column': name, 'type': col_type} for name, col_type in table_info['columns']]}
    if table_info.get('primary_key'):
        result['primary_key'] = table_info['primary_key']
    if table_info.get('foreign_keys'):
        result['foreign_keys'] = table_info['foreign_keys']
    return result


# What get_data and the question lanes report when _executeSQLQuery returns None
_QUERY_EXECUTION_FAILED = 'Query execution failed'


class MissingLlmError(ValueError):
    """A natural-language question reached a node with no llm connected."""


class _QuestionFailed(RuntimeError):
    """A question failed with a message this module wrote for the caller, safe to put on the lanes."""


# What the caller gets for a failure whose text the node did not write; the cause goes to the log only
_QUESTION_FAILED = 'Failed to answer the question'

# What begin, commit and rollback answer on a binding that ends with the call
_NEEDS_OPEN_PIPE = (
    '{tool} needs an open pipe: a transaction lives on the pipe it began on and ends when that pipe closes, and '
    'this call has no pipe of its own (a standalone tool call), so the transaction would end with the call. Open a '
    'pipe, send begin, the statements (execute) and commit or rollback as tool calls on that pipe, then close it.'
)

# What a call carrying the removed session_id argument answers, instead of ignoring it and auto-committing
_SESSION_ID_REMOVED = (
    '"session_id" is no longer accepted: a transaction belongs to the pipe it began on, not to a session id. Send '
    'begin, execute and commit (or rollback) as tool calls on one open pipe; a call without a pipe runs as a unit '
    'of its own and is committed when it succeeds.'
)

# begin's transaction modes, where the node's begin takes them (_beginTakesModes: rocketride_sql)
BEGIN_MODE_PROPERTIES: Dict[str, Dict[str, Any]] = {
    'isolation': {
        'type': 'string',
        'enum': ['read committed', 'repeatable read', 'serializable', 'read uncommitted'],
        'description': (
            "The transaction's isolation level; the database's default (read committed) when left out. "
            'read uncommitted runs as read committed on PostgreSQL; SQLite runs every transaction serializable.'
        ),
    },
    'readOnly': {
        'type': 'boolean',
        'description': 'True for a READ ONLY transaction: the database refuses its writes. PostgreSQL only.',
    },
    'deferrable': {
        'type': 'boolean',
        'description': (
            'True for DEFERRABLE: a serializable read-only transaction waits for a snapshot that can never fail '
            'with a serialization error. PostgreSQL only.'
        ),
    },
}

# Serialises the first touch of an instance's SqlSession: two tool calls on one pipe can both be its first
_SESSION_CREATE = threading.Lock()


class DatabaseInstanceBase(IInstanceBase, ABC):
    """Abstract base for the IInstance layer of any relational database node.

    Derived classes must implement ``_db_display_name()`` to provide the
    human-readable database name used in tool descriptions (e.g. 'MySQL').
    """

    IGlobal: DatabaseGlobalBase

    # This pipe's session with the database, made by the first call that needs it (`_sqlSession`) and closed by
    # `endInstance`. On the instance, never on the IGlobal: the IGlobal may serve many callers' pipes at once.
    _session: SqlSession | None = None

    # ------------------------------------------------------------------
    # Abstract interface
    # ------------------------------------------------------------------

    @abstractmethod
    def _db_display_name(self) -> str:
        """Return the human-readable database name (e.g. 'MySQL', 'PostgreSQL')."""

    @abstractmethod
    def _db_dialect(self) -> str:
        """Return the machine-readable dialect identifier (e.g. 'mysql', 'postgres').

        Surfaced to SDK callers via the ``dialect`` tool function so applications
        can branch on the underlying engine (dialect-specific SQL, type coercion, etc.).
        """

    def _databaseFieldNote(self) -> str:
        """Return what get_schema's and refresh_schema's descriptions add about their ``database`` field.

        Empty here: on a node's own connection the field is the database its configuration names. A node whose
        field is something else says so (rocketride_sql: the scope word, since it never learns the name).

        Returns:
            A sentence starting with a space, or ''.
        """
        return ''

    def _hasTransactions(self) -> bool:
        """Return whether ``begin`` opens a database transaction on this node.

        db_clickhouse overrides this to False: ClickHouse has no transactions, its
        driver's ``commit`` and ``rollback`` are no-ops and it has no savepoints, so
        the transaction tools must not promise rollback.
        """
        return True

    def _beginTakesModes(self) -> bool:
        """Return whether ``begin`` takes the transaction's modes (``isolation``, ``readOnly``, ``deferrable``).

        rocketride_sql overrides this to True, with a begin tool of its own whose input names them
        (:data:`BEGIN_MODE_PROPERTIES`): its database door sets them in the transaction's opening.
        Elsewhere begin's input names none, and ``SET TRANSACTION`` sent with execute as the transaction's first
        statement sets them, as the database itself takes it.
        """
        return False

    def _beginModes(self, args: Any) -> Dict[str, Any]:
        """Return the modes a begin call names, as ``SqlSession.begin`` takes them.

        Args:
            args: The tool input.

        Returns:
            ``{isolation, read_only, deferrable}``, each None when not named.

        Raises:
            ValueError: A mode named on a node whose begin takes none.
        """
        named = {key: args.get(key) for key in BEGIN_MODE_PROPERTIES} if isinstance(args, dict) else {}
        if not self._beginTakesModes() and any(value is not None for value in named.values()):
            raise ValueError(
                f'begin on {self._db_display_name()} takes no transaction mode: send SET TRANSACTION ISOLATION '
                'LEVEL ... (or READ ONLY) with execute as the first statement of the transaction.'
            )
        return {
            'isolation': named.get('isolation'),
            'read_only': named.get('readOnly'),
            'deferrable': named.get('deferrable'),
        }

    def _transactionPolicy(self) -> str:
        """Return the ``execute`` description's account of transactions and of a failed statement inside one."""
        name = self._db_display_name()
        # A database without transactions: say plainly that nothing is ever undone
        if not self._hasTransactions():
            return (
                f'{name} has no transactions: every statement is applied when it is sent, also after begin, '
                f'so rollback discards nothing and savepoints do not exist. A failed statement leaves the pipe '
                f'open for the next one.'
            )
        # A transactional one: outside a transaction each statement commits; inside, a failure leaves it open.
        # A result over the row cap is refused after the statement ran, so on PostgreSQL it does not abort the
        # transaction, and a commit keeps what it wrote (the rocketride_sql README says the same)
        return (
            'Outside a transaction (a standalone call, or a pipe without begin) the statement is committed when it '
            'succeeds and rolled back when it fails. After begin on an open pipe it runs in that transaction. BEGIN, '
            'COMMIT and ROLLBACK sent here do what those tools do, and need an open pipe as they do; on PostgreSQL, '
            'while a transaction is open, a text of several statements one of which starts or ends a transaction '
            'is refused: send them one call each. A '
            'failed statement inside a transaction rolls nothing back and leaves the transaction open: recover '
            'with rollback, or rollback to savepoint <name>, before sending more work on that pipe. On PostgreSQL '
            'a statement the database refuses leaves the transaction aborted until you do, and commit is refused. '
            'A result over the row cap is different: it is refused after the statement ran, so the transaction is '
            'not aborted and a commit keeps what that statement wrote; send rollback, or rollback to savepoint '
            '<name>, before the commit to discard it. Closing the pipe without commit rolls the transaction back.'
        )

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def beginInstance(self) -> None:
        """Announce this node's front end once per control (plan 3.6).

        An instance lives one binding, so the note is published on the
        control's FIRST binding that can publish it and guarded on the
        control's IGlobal: the engine merges notes by node, and a second
        message from the same node would only replace the first.
        """
        self._announceOpenTool()

    def _announceOpenTool(self) -> None:
        """Publish the ``open-tool`` status note that is this node's Explore button.

        The note names the app that talks to a database node (``rocketride.sql``)
        and this node's component id; ``{address}`` is filled per control by
        the server. No URL, no credential. Losing the note costs a button,
        never a query, so any failure is logged and swallowed; the marker is
        set only once the note went out, so a binding that could not publish
        (no identity yet, the monitor refused) leaves the next one to try.
        """
        glb = self.IGlobal
        if glb is None or getattr(glb, 'open_tool_announced', False):
            return
        try:
            node_id = glb.config.node.id
            if not node_id:
                return
            note = {
                'button-text': 'Explore',
                'open-tool': 'rocketride.sql',
                'nodeId': node_id,
                'address': '{address}',
            }
            monitorUser([note])
        except Exception as e:
            debug(f'Could not publish the open-tool note: {e}')
            return
        glb.open_tool_announced = True

    def endInstance(self) -> None:
        """Close this pipe's database session: the pipe has ended.

        The engine runs this for every instance a binding built when the binding is put back (putPipe), and that
        is how every pipe ends: the client's close (after a failed write or a cancel too), the idle reap of a pipe
        whose client vanished, the connection's disconnect, a failed open, and the end of a standalone tool call's
        own binding. A transaction still open is rolled back with the close; no explicit rollback is sent first.
        Never raises: an error here would become the put's error.
        """
        # Step 1: the instance lets go of the session first, so nothing can reach it once the close begins
        session, self._session = self._session, None
        # Step 2: close it; a session's close waits for a statement in flight and swallows a failing close
        if session is not None:
            session.close()
        super().endInstance()

    # ------------------------------------------------------------------
    # The pipe's session
    # ------------------------------------------------------------------

    def _sqlSession(self) -> SqlSession:
        """Return this pipe's session with the database, made by the first call that needs it.

        Lazy rather than in ``beginInstance``: the engine builds an instance on any touch of the binding, which
        includes a broadcast tool call probing every node for a tool another node owns, and ``dialect`` needs no
        database. A session connects only when a call does, so a pipe that never reaches the database holds no
        connection, and a binding whose ``beginInstance`` failed has none to leak.

        Returns:
            The session.
        """
        # Step 1: the common case, after the first call
        session = self._session
        if session is not None:
            return session
        # Step 2: the first call; two tool calls on one pipe may race here, and only one session may be made
        with _SESSION_CREATE:
            if self._session is None:
                self._session = self._openSqlSession()
            return self._session

    def _openSqlSession(self) -> SqlSession:
        """Make this pipe's session: the node's own connection (``EngineSqlSession``) unless a node overrides it.

        A node on the database door returns a ``DoorSqlSession`` over its scoped door instead (rocketride_sql).

        Returns:
            A new session; nothing is connected yet.
        """
        # A database without transactions takes no savepoint for the work that joins a begin
        return EngineSqlSession(self.IGlobal, transactional=self._hasTransactions())

    def _onOpenPipe(self) -> bool:
        """Return whether this binding is a pipe its caller opened and will close, not one call's own binding.

        A pipe the caller opened has an object open on it from its open until its close: the head of the chain
        holds it (``pipe.currentObject``) whichever node is asked, including one that only an agent's tool lane
        reaches. A standalone tool call borrows a pipe, invokes the tool and puts the pipe back without opening
        any object, so the head holds none.

        Returns:
            True on a pipe that outlives this call.
        """
        # The engine sets `instance`; a fixture without one has no pipe at all
        instance = self.instance
        pipe = getattr(instance, 'pipe', None) if instance is not None else None
        return pipe is not None and pipe.currentObject is not None

    def _requireExecute(self) -> None:
        """Refuse a raw-SQL tool call when the node's owner has not enabled ``allow_execute``.

        Raises:
            ValueError: The gate is off.
        """
        if not self.IGlobal.allow_execute:
            raise ValueError('execute tool is disabled for this node (set allow_execute=true)')

    @staticmethod
    def _refuseSessionId(args: Any) -> None:
        """Refuse the removed ``session_id`` argument rather than ignore it.

        The tool dispatch passes unknown arguments through, so an ignored ``session_id`` would run the statement
        as a committed unit of its own while its caller believed it inside a transaction.

        Args:
            args: The tool input.

        Raises:
            ValueError: The input carries ``session_id``.
        """
        if isinstance(args, dict) and 'session_id' in args:
            raise ValueError(_SESSION_ID_REMOVED)

    def _refuseGeneratedQueryInTransaction(self) -> None:
        """Refuse a generated query while a transaction is open on this pipe, before the LLM is asked.

        Read off the pipe's session without making one: a pipe that has none has no transaction. The statement
        paths check again under the session's lock (``SqlSession.read`` and ``explain``), so a ``begin`` that lands
        between this check and the query still keeps the query out of the transaction.

        Raises:
            GeneratedQueryInTransactionError: A transaction begin opened is open on this pipe.
        """
        # A transaction's statements arrive already written, so a model writes none of them
        session = self._session
        if session is not None and session.in_transaction:
            raise GeneratedQueryInTransactionError(GENERATED_QUERY_IN_TRANSACTION)

    # ------------------------------------------------------------------
    # Tool methods — dispatched by IInstanceBase.invoke() via @tool_function
    # ------------------------------------------------------------------

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['question'],
            'properties': {
                'question': {
                    'type': 'string',
                    'description': 'Natural-language description of the data you want to retrieve',
                },
                'limit': {
                    'type': 'integer',
                    'description': f'Maximum number of rows to return (default 250, max {DEFAULT_MAX_EXECUTE_ROWS}). Increase when you need the full result set.',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'rows': {
                    'type': 'array',
                    'description': 'Result rows returned by the query.',
                    'items': {'type': 'object'},
                },
                'sql': {'type': 'string', 'description': 'The generated SQL SELECT statement that was executed.'},
                'row_limit': {'type': 'integer', 'description': 'The row cap applied to this query.'},
                'truncated': {'type': 'boolean', 'description': 'True if rows were cut at the row limit.'},
                'valid': {'type': 'boolean', 'description': 'Whether a valid SQL query was generated.'},
                'error': {'type': 'string', 'description': 'Error message if query generation or execution failed.'},
                'answer': {
                    'type': 'string',
                    'description': 'LLM text response when the question is not a database query.',
                },
            },
        },
        description=lambda self: (
            f'Accepts a natural-language description of the data you want, converts it to a safe '
            f'SQL SELECT statement, executes it against the {self._db_display_name()} database, and returns the result rows. '
            f'No schema lookup or SQL knowledge required -- just describe what you need. '
            f'Describe the end result you want, not intermediate steps -- this tool can handle '
            f'aggregations, tokenization, joins, and complex transformations in a single request. '
            f'Results may be large -- consider using peek or store.'
        ),
    )
    def get_data(self, args):
        """Translate natural language to SQL and execute."""
        if not isinstance(args, dict):
            raise ValueError('Tool input must be a JSON object')
        question = args.get('question')
        if not question or not isinstance(question, str) or not question.strip():
            raise ValueError('"question" is required and must be a non-empty string')

        question = question.strip()
        raw_limit = args.get('limit')
        try:
            limit = max(1, min(int(raw_limit), DEFAULT_MAX_EXECUTE_ROWS)) if raw_limit is not None else 250
        except (TypeError, ValueError, OverflowError):
            # Not a number, or one no integer holds (inf, 1e999): the default
            limit = 250

        sql_result = self.get_sql({'question': question, 'limit': limit})
        if not sql_result.get('valid'):
            return sql_result

        sql_query = sql_result['sql']
        try:
            # One row past the limit, and no more, tells a cut result; the query's own LIMIT may be larger
            result = self._executeSQLQuery(sql_query, max_rows=limit + 1)
        except ResultOverflowError as e:
            # A result the door could not page (one row over its cap) is a failed query, in the gateway's words
            return {'valid': False, 'error': str(e), 'sql': sql_query, 'rows': []}
        if result is None:
            return {'valid': False, 'error': _QUERY_EXECUTION_FAILED, 'sql': sql_query, 'rows': []}

        rows = [self._sanitize_row(row) for row in result[:limit]]
        return {'valid': True, 'rows': rows, 'sql': sql_query, 'row_limit': limit, 'truncated': len(result) > limit}

    @tool_function(
        input_schema={
            'type': 'object',
            'properties': {
                'table': {
                    'type': 'string',
                    'description': 'Optional table name to get schema for. If omitted, returns schema for all tables.',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'database': {'type': 'string'},
                'tables': {'type': 'object', 'description': 'Map of table name to table definition.'},
                'error': {'type': 'string'},
            },
        },
        description=lambda self: (
            f'Returns the {self._db_display_name()} database schema including all tables, columns, types, primary keys, '
            f'and foreign key relationships. Pass a table name to get the schema for a single table, '
            f'or omit it to get the full database schema. '
            f'Do NOT call this preemptively -- only use when get_data fails or returns unexpected results.'
            f'{self._databaseFieldNote()}'
        ),
    )
    def get_schema(self, args):
        """Return the database schema the session holds.

        Serves the session's snapshot: on a node's own connection
        ``IGlobal.db_schema``, reflected in ``beginGlobal`` and replaced by
        each ``refresh_schema`` call; through the door, the gateway's cache.
        DDL run since the last reflection (through ``execute``) may not be
        visible here — use ``refresh_schema`` after changing the schema.
        """
        if args is not None and not isinstance(args, dict):
            raise ValueError('Tool input must be a JSON object or empty')
        if not args:
            args = {}

        table_filter = args.get('table')
        session = self._sqlSession()
        db_schema = session.schema()

        if table_filter:
            table_info = db_schema.get(table_filter)
            if table_info is None:
                return {'error': f'Table "{table_filter}" not found', 'database': session.database}
            return {'database': session.database, 'tables': {table_filter: _format_table(table_info)}}

        return {
            'database': session.database,
            'tables': {name: _format_table(info) for name, info in db_schema.items()},
        }

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['question'],
            'properties': {
                'question': {'type': 'string', 'description': 'Natural-language question to convert into a SQL query'},
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'sql': {'type': 'string'},
                'valid': {'type': 'boolean'},
                'error': {'type': 'string'},
                'answer': {'type': 'string'},
            },
        },
        description=lambda self: (
            f'Accepts a natural-language description and returns the equivalent {self._db_display_name()} SQL SELECT statement without executing it. Only use when the user explicitly asks to see the SQL -- for actual data retrieval, use get_data instead.'
        ),
    )
    def get_sql(self, args):
        """Translate natural language to SQL without executing."""
        if not isinstance(args, dict):
            raise ValueError('Tool input must be a JSON object')
        question = args.get('question')
        if not question or not isinstance(question, str) or not question.strip():
            raise ValueError('"question" is required and must be a non-empty string')

        question = question.strip()
        limit = args.get('limit', 250)
        result = self._buildSQLQuery(question, limit=limit)

        is_valid = parse_bool(result.get('isValid', False))
        sql_query = result.get('query', '')

        if is_valid and sql_query and is_sql_safe(sql_query):
            return {'sql': sql_query, 'valid': True}
        elif is_valid and sql_query:
            return {'error': 'Generated query contains unsafe SQL', 'sql': sql_query, 'valid': False}
        elif result.get('error'):
            # EXPLAIN rejected the query on every attempt (or the LLM reported an
            # error) -- surface the error instead of the rejected SQL, so callers
            # can tell this apart from a genuinely off-topic question.
            return {'error': result['error'], 'valid': False}
        else:
            return {'answer': sql_query, 'valid': False}

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['sql'],
            'properties': {
                'sql': {'type': 'string', 'description': 'Raw SQL statement to execute.'},
                'params': {'type': 'array', 'description': 'Optional positional bind values for $1..$n.'},
                'row_mode': {
                    'type': 'string',
                    'enum': ['object', 'array'],
                    'description': "Row shape: 'object' (default) returns dict rows; 'array' returns positional lists (column order preserved, duplicate names kept).",
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'rows': {'type': 'array', 'items': {'type': ['object', 'array']}},
                'affected_rows': {'type': 'integer'},
            },
        },
        description=lambda self: (
            f'Execute a raw SQL statement against this {self._db_display_name()} database. '
            f'Bypasses LLM translation and SQL safety checks. {self._transactionPolicy()}'
        ),
    )
    def execute(self, args):
        """Execute a raw SQL statement on this pipe's connection: in its open transaction, or as a unit of its own."""
        # Step 1: the statement, and the owner's gate on raw SQL
        if not isinstance(args, dict):
            raise ValueError('Tool input must be a JSON object')
        sql = args.get('sql')
        if not sql or not isinstance(sql, str) or not sql.strip():
            raise ValueError('"sql" is required and must be a non-empty string')
        self._requireExecute()
        # A connection that may not write: anything but one read-shaped statement is refused before it is sent,
        # since with no read-only user the node holds the main login, which the database would let write
        if not self.IGlobal.may_write and not is_sql_safe(sql):
            raise write_refused(self.IGlobal.connection)
        # The text is trimmed here, once, so what Step 3 reads is what Step 4 sends
        sql = sql.strip()

        # Step 2: the arguments, checked before anything is sent; a removed session_id is refused, not ignored
        self._refuseSessionId(args)
        params = args.get('params')
        self._validateExecuteParams(params)
        row_mode = args.get('row_mode', 'object')
        if row_mode not in ('object', 'array'):
            raise ValueError("\"row_mode\" must be 'object' or 'array'")

        # Step 3: a transaction's start or end sent as SQL is refused where the begin tool is: this call's binding
        # ends with the call, so BEGIN would answer success and hold nothing
        if self._hasTransactions() and not self._onOpenPipe():
            control = self._sqlSession().transaction_control(sql)
            if control is not None:
                raise ValueError(_NEEDS_OPEN_PIPE.format(tool=control[0]))

        # Step 4: one path whether or not a transaction is open, so a failure reads the same either way
        result = self._executeRawQuery(sql, params, row_mode)
        rows = [self._sanitize_row(row) for row in result['rows']]
        return {'rows': rows, 'affected_rows': result['affected_rows']}

    @staticmethod
    def _validateExecuteParams(params: Any) -> None:
        """Reject a ``params`` argument that is not an array before anything is dispatched.

        The binding (``db_connection._execute_bound``) reads ``$n`` as
        ``params[n - 1]``, so a JSON object would fail from inside it with an
        error that tells the caller nothing.

        The placeholder range check is the binding's own and applies when
        ``params`` is non-empty. Only a ``$n`` that is code by the dialect's
        lexical rules is a placeholder -- one inside a string literal, a quoted
        identifier, a dollar-quoted body or heredoc, or a comment is not -- and
        an index past ``len(params)`` raises
        ``ValueError('placeholder $n out of range for k param(s)')``. ``None``
        and an empty list mean "no binds": the statement is sent exactly as
        written, so a literal ``$1`` reaches the database unchanged and its own
        complaint is what the caller gets back.
        """
        if params is None:
            return
        if not isinstance(params, list):
            raise ValueError('"params" must be an array of positional bind values')

    @tool_function(
        input_schema={'type': 'object', 'properties': {}},
        output_schema={
            'type': 'object',
            'properties': {
                'ok': {'type': 'boolean'},
                'nodeId': {
                    'type': 'string',
                    'description': 'The node holding the transaction: send its statements, commit and rollback to it.',
                },
            },
        },
        description=lambda self: (
            f"Begin a transaction on this pipe's connection to the {self._db_display_name()} database. Needs an "
            f'open pipe: send begin, the statements (execute) and commit or rollback as tool calls on that pipe, '
            f'then close it. The transaction lasts until commit or rollback; a pipe that is closed, cancelled or '
            f'reaped idle without a commit has it rolled back. One transaction per pipe at a time. The answer '
            f'names the node that holds it (nodeId): target every later call of the transaction at that node.'
            + (
                ' Name isolation (read committed, repeatable read, serializable), readOnly or deferrable to set the '
                "transaction's mode; SET TRANSACTION ... sent with execute as its first statement does the same. A "
                'serializable transaction may fail with SQLSTATE 40001 (could not serialize access): roll it back '
                'and run it again.'
                if self._beginTakesModes()
                else ''
            )
            if self._hasTransactions()
            else f'{self._db_display_name()} has no transactions: begin opens none. Every statement sent with '
            f'execute is applied when it is sent, and commit and rollback undo nothing. Needs an open pipe, as on '
            f'a transactional database.'
        ),
    )
    def begin(self, args):
        """Begin a transaction on this pipe; refused on a binding that ends with the call.

        The answer names this node (``nodeId``) when the engine gave it one, so a caller that sent ``begin`` to no
        node in particular sends the transaction's statements here too, never to another node that also has an
        ``execute`` tool and would run them outside the transaction.
        """
        # Step 1: the owner's gate, the removed session_id refused rather than ignored, and the modes named
        self._requireExecute()
        self._refuseSessionId(args)
        modes = self._beginModes(args)
        # Step 2: a standalone call's binding ends with the call, and the transaction would end with it
        if not self._onOpenPipe():
            raise ValueError(_NEEDS_OPEN_PIPE.format(tool='begin'))
        # Step 3: the transaction opens on this pipe's session, in its modes, and lasts until commit, rollback or
        # the pipe's end
        named = {key: value for key, value in modes.items() if value is not None}
        self._sqlSession().begin(**named)
        # Step 4: the node's id as the engine's tool dispatch matches it, so the caller can pin the transaction here
        node_id = getattr(getattr(self.instance, 'pipeType', None), 'id', '')
        return {'ok': True, 'nodeId': node_id} if isinstance(node_id, str) and node_id else {'ok': True}

    @tool_function(
        input_schema={'type': 'object', 'properties': {}},
        output_schema={'type': 'object', 'properties': {'ok': {'type': 'boolean'}}},
        description=lambda self: (
            'Commit the transaction begin opened on this pipe. The pipe stays open for more work.'
            if self._hasTransactions()
            else f'End what begin started on this pipe. It commits nothing: {self._db_display_name()} applied '
            f'every statement when it was sent.'
        ),
    )
    def commit(self, args):
        """Commit this pipe's transaction; where the database has none it only ends what begin started."""
        return self._finishTx(args, commit=True)

    @tool_function(
        input_schema={'type': 'object', 'properties': {}},
        output_schema={'type': 'object', 'properties': {'ok': {'type': 'boolean'}}},
        description=lambda self: (
            'Roll back the transaction begin opened on this pipe. The pipe stays open for more work.'
            if self._hasTransactions()
            else f'End what begin started on this pipe. This undoes nothing: {self._db_display_name()} applied '
            f'every statement when it was sent.'
        ),
    )
    def rollback(self, args):
        """Roll back this pipe's transaction; where the database has none it only ends what begin started."""
        return self._finishTx(args, commit=False)

    def _finishTx(self, args, *, commit: bool):
        """Shared commit/rollback: the gate, the pipe, then the transaction on this pipe's connection.

        A commit refused before COMMIT reached the database (``SqlSession.finish``) raises with the
        ``TRANSACTION_NOT_COMMITTED`` code, which reaches the client: nothing was committed, for certain. The same
        refusal of a transaction in which anything was written (a statement sent through execute, an insert lane's
        batch) carries no code, since some of it may be in the database already, and neither does a failure of the
        COMMIT itself, the database's own: whether it was applied is not known.
        """
        # Step 1: the owner's gate, and the removed session_id refused rather than ignored
        self._requireExecute()
        self._refuseSessionId(args)
        # Step 2: a standalone call cannot reach a transaction: it lives on the pipe it began on
        tool = 'commit' if commit else 'rollback'
        if not self._onOpenPipe():
            raise ValueError(_NEEDS_OPEN_PIPE.format(tool=tool))
        # Step 3: finish it. A refusal before COMMIT passes through with its code, when it has one; a database
        # failure is reported like execute's, without the statement echo, and with no code
        session = self._sqlSession()
        try:
            session.finish(commit=commit)
        except Exception as e:
            if not _isDbFailure(e):
                raise
            error(f'Error during {tool} on this pipe: {e}')
            raise RuntimeError(f'{tool} failed: {session.format_error(e)}') from None
        return {'ok': True}

    @tool_function(
        input_schema={
            'type': 'object',
            'properties': {},
        },
        output_schema={
            'type': 'object',
            'properties': {
                'dialect': {'type': 'string', 'description': 'Database engine identifier.'},
            },
        },
        description='Return the database engine dialect (e.g. postgres, mysql, neo4j).',
    )
    def dialect(self, args):
        """Return the database engine dialect."""
        return {'dialect': self._db_dialect()}

    @tool_function(
        input_schema={'type': 'object', 'properties': {}},
        output_schema={
            'type': 'object',
            'properties': {
                'database': {'type': 'string'},
                'tables': {'type': 'object', 'description': 'Map of table name to table definition.'},
                'refreshed_at': {'type': 'string', 'description': 'UTC ISO-8601 time the reflection completed.'},
            },
        },
        description=lambda self: (
            f'Re-reads the {self._db_display_name()} schema from the database and returns it, in the same '
            f'shape as get_schema plus a refreshed_at timestamp. get_schema serves the snapshot the node '
            f'currently holds -- the start-up reflection until a refresh_schema call replaces it -- so '
            f'tables and columns created or altered since the last reflection are invisible to it. '
            f'Call this after running DDL.'
            f'{self._databaseFieldNote()}'
        ),
    )
    def refresh_schema(self, args):
        """Re-read the database schema, replace the snapshot the session holds, and return it.

        The schema the session holds is the one the natural-language path
        describes to the LLM (``_buildSQLQueryOnce`` -> ``describe_schema``),
        so refreshing it also stops ``get_data`` / ``get_sql`` writing queries
        against a table shape that no longer exists. On a node's own
        connection the session republishes the IGlobal's two caches under the
        node's reflection lock, all or nothing (``EngineSqlSession.schema``);
        through the door the gateway drops its cache and reads the target
        again. Declares no input; anything passed is ignored.

        A walk that fails publishes nothing: the node keeps serving the schema
        it had and says the refresh failed. The dropped-table case is reported
        in its own words because SQLAlchemy raises ``NoSuchTableError`` for it,
        whose only argument is the table name: formatted like any other driver
        error it would read ``Schema refresh failed: <name>``.
        """
        session = self._sqlSession()
        try:
            refreshed = session.schema(refresh=True)
        except NoSuchTableError as e:
            # The "dropped mid-walk" case raises this, and it is the one
            # reflection failure with no driver sentence behind it:
            # SQLAlchemy builds it from the table name alone, so `args[0]`
            # IS the name and the generic formatter would answer
            # "Schema refresh failed: ghost" -- a bare noun the caller
            # cannot tell from a database message. Name what happened.
            missing = e.args[0] if e.args else str(e)
            error(
                f'Failed to refresh the schema of database "{session.database}": '
                f'table "{missing}" disappeared between the table list and its reflection'
            )
            raise RuntimeError(
                f'Schema refresh failed: table "{missing}" disappeared while it was being reflected'
            ) from None
        except Exception as e:
            # The full exception -- statement echo and all -- goes to the
            # server log; the caller gets the driver's own sentence. This
            # tool is not behind the `allow_execute` gate, so `str(e)` here
            # would hand the reflection statement to a caller who was never
            # granted raw SQL.
            error(f'Failed to refresh the schema of database "{session.database}": {e}')
            # `from None` keeps the driver traceback out of the tool response.
            raise RuntimeError(f'Schema refresh failed: {session.format_error(e)}') from None
        refreshed_at = datetime.now(timezone.utc).isoformat()

        # Rendering is pure formatting over `refreshed`, the schema THIS call
        # read: a refresh that overtook this one has published its own map,
        # and this call still owes its caller the schema it reflected.
        tables = {name: _format_table(info) for name, info in refreshed.items()}
        return {'database': session.database, 'tables': tables, 'refreshed_at': refreshed_at}

    # ------------------------------------------------------------------
    # Sanitization helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _sanitize_value(val):
        """Convert a single database value to a JSON-serializable type (``db_connection.sanitize_value``)."""
        return sanitize_value(val)

    @staticmethod
    def _sanitize_row(row):
        """Ensure every value in a result row is JSON-serializable (``db_connection.sanitize_row``)."""
        return sanitize_row(row)

    # ------------------------------------------------------------------
    # SQL query helpers
    # ------------------------------------------------------------------

    def _buildSQLQuery(self, question_text: str, *, limit: int = 250) -> dict:
        """Generate a SQL query and validate it with EXPLAIN, retrying on failure.

        Calls ``_buildSQLQueryOnce`` to ask the LLM, then runs ``EXPLAIN`` on
        the result.  If EXPLAIN rejects the query the error is fed back to the
        LLM and another attempt is made, up to ``IGlobal.max_validation_attempts``
        times.  Returns the last LLM response if EXPLAIN eventually accepts it;
        if every attempt is rejected, the result is forced to ``isValid: False``
        with the last EXPLAIN error carried in ``error``. An ``error`` the LLM
        puts in its own reply becomes ``_QUESTION_FAILED`` (its text goes to the
        log), so ``error`` in the result is always text the node wrote.

        This is where every generated-query path (``get_sql``, ``get_data``
        through it, and the questions lane) first reaches the LLM, so a
        transaction open on the pipe refuses the question here, before the LLM
        is asked.

        Args:
            question_text: The natural-language question.
            limit: The row limit the generated query must apply.

        Returns:
            The LLM's reply as a dict with ``isValid`` and ``query``, plus ``error`` when the question failed.

        Raises:
            GeneratedQueryInTransactionError: A transaction is open on this pipe; the LLM was not asked.
        """
        # Step 1: no generated query inside the caller's transaction, refused before the LLM costs anything
        self._refuseGeneratedQueryInTransaction()

        # Step 2: the retry loop's memory of what the LLM wrote last and what the database said about it
        previous_sql: str | None = None
        last_error: str | None = None
        result: dict = {}

        for attempt in range(self.IGlobal.max_validation_attempts):
            result = self._buildSQLQueryOnce(question_text, limit=limit, previous_sql=previous_sql, error=last_error)
            # The prompt asks for no error key: whatever the LLM wrote there is its text, not ours
            if result.get('error'):
                warning(f'The LLM reported an error for the question: {result["error"]}')
                result['error'] = _QUESTION_FAILED

            is_valid = parse_bool(result.get('isValid', False))
            sql_query = result.get('query', '')

            # If the LLM decided the question isn't a DB query, or the safety
            # check rejects the SQL, return immediately — no point running EXPLAIN.
            if not is_valid or not sql_query or not is_sql_safe(sql_query):
                return result

            # Validate the generated SQL against the live database, on this pipe's connection.
            ok, explain_error = self._explain(sql_query)
            if ok:
                return result

            # EXPLAIN rejected the query — log and feed the error back so the
            # LLM can produce a corrected statement on the next attempt.
            warning(
                f'SQL validation attempt {attempt + 1}/{self.IGlobal.max_validation_attempts} failed: {explain_error}'
            )
            previous_sql = sql_query
            last_error = explain_error

        warning(f'SQL validation failed after {self.IGlobal.max_validation_attempts} attempt(s); rejecting the query.')
        # Every EXPLAIN attempt failed. Force isValid False so callers (get_sql,
        # get_data, writeQuestions) don't execute a query the database already
        # refused; keep the last query for context and carry the EXPLAIN error
        # so callers can tell this apart from a non-SQL question.
        result['isValid'] = False
        result['error'] = last_error or 'SQL validation failed'
        return result

    def _explain(self, query: str) -> tuple[bool, str]:
        """Ask the database to plan ``query`` on this pipe's session, read-only and outside any transaction.

        Args:
            query: The generated SQL.

        Returns:
            ``(True, '')`` when the database plans it, else ``(False, message)``.

        Raises:
            GeneratedQueryInTransactionError: A transaction opened on this pipe since the question was taken;
                nothing is sent.
        """
        session = self._sqlSession()
        try:
            # The pipe's own session, the one its generated query will run on; refused under its lock when a
            # transaction is open on it, so the plan never runs inside the caller's transaction
            return session.explain(query)
        except Exception as e:
            # Connecting failed before EXPLAIN could run: reported like a refused plan, in the driver's own words
            # without the statement echo, as it was when the EXPLAIN opened its own connection
            if not _isDbFailure(e):
                raise
            warning(f'EXPLAIN validation could not reach the database: {e}')
            return False, session.format_error(e)

    def _buildSQLQueryOnce(
        self, question_text: str, *, limit: int = 250, previous_sql: str | None = None, error: str | None = None
    ) -> dict:
        """Single LLM call: translate a natural-language question into SQL.

        ``previous_sql`` and ``error`` are supplied on retry attempts so the
        LLM knows what it generated before and what the database rejected,
        giving it the context needed to produce a corrected query.

        Returns the parsed JSON dict from the LLM with keys ``isValid`` and
        ``query``.

        Raises:
            MissingLlmError: no LLM is connected to the node.
        """
        # The llm connection is optional: only natural-language questions use
        # it, while raw SQL through the execute tool never does.
        if not self.instance.getControllerNodeIds('llm'):
            raise MissingLlmError(
                f'No LLM is connected to this {self._db_display_name()} node. '
                'Natural-language questions need an llm connection; raw SQL through '
                'the execute tool (client.database.query) works without one.'
            )

        def describe_schema(schema: dict) -> str:
            """Format the db_schema dict into a concise text block for the LLM."""

            def simplify_type(sql_type: str) -> str:
                # Strip COLLATE clauses (e.g. VARCHAR(255) COLLATE utf8mb4_general_ci)
                # so the LLM sees clean type names.
                return sql_type.split('COLLATE')[0].strip().upper()

            lines = []
            for table_name, table_info in schema.items():
                columns = table_info.get('columns', [])
                if not columns:
                    continue
                lines.append(f'Table `{table_name}`:')
                pk_cols = set(table_info.get('primary_key', []))
                for name, sql_type in columns:
                    pk_marker = ' [PK]' if name in pk_cols else ''
                    lines.append(f'  {name}: {simplify_type(sql_type)}{pk_marker}')
                for fk in table_info.get('foreign_keys', []):
                    src = ', '.join(fk['columns'])
                    ref_table = fk['referred_table']
                    ref_cols = ', '.join(fk['referred_columns'])
                    lines.append(f'  FK: ({src}) -> {ref_table}({ref_cols})')
                lines.append('')
            return '\n'.join(lines).strip()

        db_schema_description = describe_schema(self._sqlSession().schema())

        question: Question = Question(type=QuestionType.QUESTION, role='You are a technical assistant.')
        question.addQuestion(question_text)

        if self.IGlobal.db_description:
            question.addContext(f'Database description: {self.IGlobal.db_description}')

        question.addContext(db_schema_description)
        question.expectJson = True

        question.addInstruction(
            'SQL Query Generation Guidelines',
            'Generate a query based only on the tables provided in context.',
        )
        question.addInstruction(
            'LIMIT',
            f'Limit the results to {limit} rows.',
        )
        question.addInstruction(
            'Formatting',
            'Do not wrap the SQL query in markdown (e.g., no triple backticks or language identifiers) and abide by formatting in the provided examples.',
        )
        question.addInstruction(
            'Commands',
            'You are only permitted to use SELECT. Avoid any unsafe operations (e.g., DELETE, UPDATE, INSERT).',
        )
        question.addInstruction(
            'Ambiguity',
            "If the user's question is ambiguous, make reasonable assumptions and attempt to craft a query. If you infer that the user's question or command is entirely unrelated to querying the database, attempt to answer the question in a manner similar to the provided by the example.",
        )

        # Concrete SQL example so the LLM understands the expected output shape.
        question.addExample(
            'Tell me the salaries of department managers',
            {
                'isValid': 'true',
                'query': (
                    'SELECT dm.emp_no, e.first_name, e.last_name, s.salary\nFROM dept_manager dm\nJOIN employees e ON dm.emp_no = e.emp_no\nJOIN salaries s ON dm.emp_no = s.emp_no\nWHERE CURRENT_DATE BETWEEN s.from_date AND s.to_date\nLIMIT 250'
                ),
            },
        )
        # Off-topic example so the LLM knows how to handle non-DB questions.
        question.addExample(
            'When did the Visigoths sack Rome?',
            {
                'isValid': 'false',
                'query': 'The Visigoths sacked Rome in 410 AD, under the leadership of their king, Alaric I.',
            },
        )

        # On a retry, provide the rejected SQL and the EXPLAIN error so the
        # LLM knows exactly what was wrong and can produce a corrected query.
        if previous_sql and error:
            question.addContext(
                f'Your previous attempt produced the following SQL:\n\n{previous_sql}\n\nThe database rejected it with this error:\n\n{error}\n\nPlease fix the query and try again.'
            )

        result = self.instance.invoke(IInvokeLLM.Ask(question=question))

        # The reply is the Answer's JSON item (the question expects JSON); an error answer has none
        reply = result.getJson() if result and not result.error else None
        if not reply:
            raise ValueError('LLM failed to return a SQL query.')

        return reply

    def _executeSQLQuery(self, query: str, max_rows: int | None = None) -> list[dict] | None:
        """Execute a generated SELECT on this pipe's session, read-only and time-limited, and return its rows.

        It never runs inside the caller's transaction: with one open on the pipe it is refused before anything is
        sent (``SqlSession.read``).

        A query that the database's own parse refuses (``_generated_sql_refusal``) does not run.

        Args:
            query: The generated SQL.
            max_rows: Read no more than this many rows; None reads the whole result.

        Returns:
            One dict per row, or None when the database refused or failed the query.

        Raises:
            GeneratedQueryInTransactionError: A transaction is open on this pipe; nothing is sent.
            ResultOverflowError: Through the door, a page of the result over the gateway's cap (a single row over
                64 MiB); a node's own connection never raises it.
            Exception: Any error that is not a database failure, such as the RuntimeError of a dialect without a
                read-only mode.
        """
        try:
            # The pipe's session, refused under its lock while a transaction is open on it, read-only and
            # time-limited for this one statement
            return self._sqlSession().read(query, max_rows=max_rows)

        except Exception as e:
            # Not only SQLAlchemyError: the clickhouse+native:// connector raises its own DatabaseException,
            # including when readonly=1 refuses a write
            if not _isDbFailure(e):
                raise
            error(f'Error executing SQL query: {e}')
            # The door's overflow keeps its own sentence: get_data answers {valid: false} with it, and the
            # questions lane writes it, instead of the bare "Query execution failed"
            if isinstance(e, ResultOverflowError):
                raise
            return None

    def _executeRawQuery(self, query: str, params: list | None = None, row_mode: str = 'object') -> dict:
        """Execute a raw SQL statement (read or write) without LLM or safety gating, on this pipe's session.

        With no transaction open on the pipe the statement is a unit of its
        own: committed when it succeeds, rolled back when it fails. After
        ``begin`` it runs in that transaction, and a failure leaves the
        transaction open for the caller to roll back. Returns
        ``{'rows': [...], 'affected_rows': N}``; there is no failure return
        value, every failure raises, and it reads the same inside a
        transaction and outside one. A SQLAlchemy error
        is logged via ``error()`` and re-raised as ``RuntimeError`` carrying
        the DRIVER's own message: the caller wrote the statement, so the caller
        is who needs to read "no such column: foo" — collapsing every failure
        into one opaque string made a typo, a missing table, and a permission
        error indistinguishable. A ``max_execute_rows``
        overflow raises ``RuntimeError`` from *inside* the unit so it rolls
        back — otherwise a write (e.g. ``INSERT ... RETURNING``) would commit
        even though ``execute()`` reports failure; inside the caller's
        transaction it stays pending there until the caller rolls back.

        SELECT results are bounded by ``IGlobal.max_execute_rows`` to keep a
        large query from exhausting worker memory.
        """
        session = self._sqlSession()
        try:
            # The pipe's session decides: the open transaction, or a unit of the statement's own
            return session.execute(query, params, row_mode, self.IGlobal.max_execute_rows)

        except Exception as e:
            # Both driver shapes, and nothing else. `_isDbFailure` carries the
            # reasoning: the dialect-wrapped SQLAlchemy exception, and the
            # unwrapped `DatabaseException` the `clickhouse+native://` connector
            # raises, whose raw text (server stack trace and the statement
            # fragment at the error position included) used to go straight to
            # the caller. Anything else is re-raised untouched -- the
            # max_execute_rows `RuntimeError` above all, whose wording and
            # rollback callers depend on.
            #
            # The recovery policy after a failure inside a transaction is NOT
            # appended to this message, so a failure reads with the same bytes
            # inside a transaction and outside one. It is stated in the
            # `execute` tool description instead (`_transactionPolicy`), which
            # every agent reads before calling, and in the node READMEs.
            if not _isDbFailure(e):
                raise
            error(f'Error executing raw SQL query: {e}')
            # `from None` keeps the driver traceback out of the tool response;
            # the formatted message already carries what the caller needs.
            raise RuntimeError(f'SQL execution failed: {session.format_error(e)}') from None

    def _formatResultAsMarkdown(self, result: Any) -> str:
        """Convert a query result to a markdown table string."""
        headers = None
        data = []

        if isinstance(result, list) and result:
            first = result[0]
            if isinstance(first, dict):
                headers = list(first.keys())
                data = [[str(row.get(key, '')) for key in headers] for row in result]
            elif isinstance(first, (list, tuple)):
                data = [[str(cell) for cell in row] for row in result]
            else:
                data = [[str(row)] for row in result]
        elif isinstance(result, tuple) and len(result) == 2:
            headers, rows = result
            data = [[str(cell) for cell in row] for row in rows]
        else:
            data = [[str(result)]]

        return Table.generate_markdown_table(data, headers)

    # ------------------------------------------------------------------
    # Pipeline lane handlers
    # ------------------------------------------------------------------

    def writeQuestions(self, question: Question) -> None:
        """Handle an incoming question: translate to SQL, execute, and emit results.

        Refused while a transaction is open on this pipe (``_buildSQLQuery``): the refusal reaches the text and
        answers lanes, or fails the question when neither is wired, like any message the node writes.
        """
        # Step 1: a question with no text has nothing to translate
        question_text = question.questions[0].text if question.questions else None
        if not question_text:
            warning('No question text provided.')
            return

        # Step 2: the lanes decide where a result, or a failure, is written
        lanes = self.instance.getListeners()

        try:
            # Ask the LLM to translate the natural-language question into SQL; refused first while a transaction
            # is open on this pipe
            query_json = self._buildSQLQuery(question_text)
            sql_query = query_json.get('query')
            is_valid_query = parse_bool(query_json.get('isValid', False))

            # The EXPLAIN repair loop gave up (`query` still holds the rejected SQL,
            # not an answer) or the LLM reported an error. Report it, never print it as prose.
            if query_json.get('error'):
                raise _QuestionFailed(query_json['error'])
            # The LLM claimed valid SQL but it fails the safety gate: same rule
            # -- surface the rejection, never emit the unsafe SQL as prose/data.
            if is_valid_query and sql_query and not is_sql_safe(sql_query):
                raise _QuestionFailed('Generated query contains unsafe SQL')
            # Neither SQL to run nor a prose answer: report it instead of emitting the text 'None'
            if not sql_query:
                raise _QuestionFailed('The LLM returned neither a query nor an answer')

            executed = is_valid_query and bool(sql_query)
            # When the LLM decides it isn't a DB question, `sql_query` holds its prose answer.
            result = self._executeSQLQuery(sql_query) if executed else sql_query
            # The database rejected the statement at run time (the cause is in the log)
            if executed and result is None:
                raise _QuestionFailed(_QUERY_EXECUTION_FAILED)

        except Exception as e:
            # The caller needs to know the question failed, not only the log: on the
            # text/answers lanes when one is wired, otherwise through the engine's
            # error path (a table-only pipeline has no lane that carries an error),
            # which hands the exception's text to the client too. Only messages
            # written here reach the caller either way; any other exception text can
            # carry the LLM's reply or a provider's internals, so it stays in the log.
            error(f'Error handling question: {e}')
            written_here = isinstance(
                e,
                (
                    _QuestionFailed,
                    MissingLlmError,
                    GeneratedQueryInTransactionError,
                    DoorRefusalError,
                    ResultOverflowError,
                ),
            )
            if 'text' not in lanes and 'answers' not in lanes:
                if written_here:
                    raise
                raise _QuestionFailed(_QUESTION_FAILED) from None
            self._emitError(str(e) if written_here else _QUESTION_FAILED, lanes)
            return

        # Outside the try: a lane write runs the downstream nodes, so their failure fails the question with their own error
        self._emit(result, lanes, executed=executed)

    def _emitError(self, message: str, lanes) -> None:
        """Emit a validation/safety error to the wired lanes, never a rejected query as prose.

        The answers lane wraps the message as ``{'error': message}`` JSON (matching
        graph_instance_base.py), so a real prose answer and an error are structurally
        distinguishable one lane down -- both would otherwise be indistinguishable
        plain strings.
        """
        if 'text' in lanes:
            self.instance.writeText(message)
        if 'answers' in lanes:
            answer = Answer()
            answer.setAnswer(json.dumps({'error': message}))
            self.instance.writeAnswers(answer)

    def _emit(self, result, lanes, *, executed: bool) -> None:
        """Write a query result to whichever of the text/table/answers lanes are wired.

        ``executed`` distinguishes real query results from a rejected/prose
        fallback -- the table lane and the answers lane's markdown formatting
        must key off whether the query actually ran, not just whether the LLM
        claimed the SQL was valid.
        """
        if 'text' in lanes:
            self.instance.writeText(str(result))

        if 'table' in lanes and executed and result:
            self.instance.writeTable(self._formatResultAsMarkdown(result))

        if 'answers' in lanes:
            answer = Answer()
            answer.setAnswer(self._formatResultAsMarkdown(result) if executed and result else str(result))
            self.instance.writeAnswers(answer)

    def writeTable(self, markdown: str) -> None:
        """Handle incoming markdown table data — parse and insert into the database."""
        if not markdown or not markdown.strip():
            debug('No table data provided.')
            return

        # Table.parse_markdown_table handles separator detection robustly and
        # auto-converts numeric strings to int/float, which produces better
        # type inference when _insertData creates a new table from the data.
        headers, items = Table.parse_markdown_table(markdown)

        if not headers or not items:
            warning(f'Could not parse markdown table data. Raw data: {markdown[:200]}...')
            return

        # Convert from (headers, list-of-lists) to the list-of-dicts that
        # _insertData expects.
        rows = [dict(zip(headers, row)) for row in items]

        self._insertData(rows)

    def writeAnswers(self, answer: Answer) -> None:
        """Handle incoming structured answer data — extract JSON rows and insert."""
        items = answer.getJson()

        if not items:
            debug('No items to insert.')
            return

        self._insertData(items)

    # ------------------------------------------------------------------
    # Data insertion
    # ------------------------------------------------------------------

    def _insertData(self, items: List[Dict[str, Any]]) -> None:
        """Insert rows into the node's table on this pipe's session, auto-creating the table if needed.

        Outside a transaction the batch is a unit of its own, committed when every row of it is in. Inside the
        pipe's open transaction it joins it, in a savepoint, so a row the database refuses undoes the batch alone
        and the caller's earlier writes stay. Nothing else on the pipe runs between the batch's table check, its
        CREATE and its INSERT (``SqlSession.insert_rows``).

        Args:
            items: The rows.

        Raises:
            CredentialRefused: The node's connection does not let it write (code ``not_allowed``).
            TransactionAbortedError: The pipe's transaction was already aborted; nothing runs in it.
            DatabaseStatementError: The door reported a failure ahead of the INSERT; the message is the gateway's.
            RuntimeError: The table could not be created, the database refused the batch, or a database failure
                nothing had worded (a failed connect, for one), raised with its text left in the server log.
        """
        # Step 1: nothing to insert, nothing to connect
        if not items:
            debug('No items to insert.')
            return

        # Step 1b: a node whose connection handed it no write login writes nothing, and sends nothing
        if not self.IGlobal.may_write:
            raise write_refused(self.IGlobal.connection)

        # Step 2: the session runs the whole batch, held from its table check to its insert; a failure fails the lane
        table = self.IGlobal.table
        try:
            self._sqlSession().insert_rows(table, items)
        except Exception as e:
            error(f'Error on the insert lane for "{table}": {e}')
            if isinstance(e, DatabaseStatementError) or not _isDbFailure(e):
                # Already worded for the caller (a statement the door reports as failed is the gateway's to word):
                # raised as it is
                raise
            # A database failure nothing has worded (a failed connect, for one): its text stays in the log
            raise RuntimeError(f'Insert into "{table}" failed; the server log names the cause') from None
