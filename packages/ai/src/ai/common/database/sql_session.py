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

"""One pipe's SQL session: the one seam every database call of ``DatabaseInstanceBase`` goes through.

A database node's instance reaches its database only through a ``SqlSession``, one per pipe, made by the first call
that needs it and closed by ``endInstance``. Two kinds serve it:

- ``EngineSqlSession`` runs the statements on R10's ``PipeConnection``, in the engine, for the nodes that connect to
  a customer's own server from their configuration (db_postgres, db_mysql, db_clickhouse and every other node on
  ``DatabaseGlobalBase``). It sends the statements those nodes sent before the seam, but a transaction's start and
  end sent as SQL, which are its own begin and finish.
- ``DoorSqlSession`` (``door_session``) sends them through the node's database door (``self.database``), for the
  node on a RocketRide database (rocketride_sql): the server runs them, and nothing in the engine holds a DSN.

What the seam keeps, whichever side runs the statement:

- A transaction lasts across tool calls on one pipe, from ``begin`` to ``finish``; outside one every statement is a
  unit of its own, committed when it succeeds and rolled back when it fails or its result overflows.
- A generated query (``read``, ``explain``) is refused while a transaction is open: the instance refuses before the
  LLM is asked, and the session refuses again under its lock, so a ``begin`` racing the query cannot let it in.
- The insert lane's batch joins an open transaction in a savepoint: a failure undoes the batch alone.
- A commit of a transaction an earlier statement aborted is rolled back and refused (``AbortedCommitError``).
"""

from __future__ import annotations

import json
import re
import threading
from abc import ABC, abstractmethod
from contextlib import contextmanager
from typing import Any, Dict, Iterable, Iterator, List, Optional, Set, Tuple

from rocketlib import debug, error
from rocketlib.credentials import CredentialRefused
from sqlalchemy import Integer, MetaData, Table as SQLTable, insert, text
from sqlalchemy.exc import NoSuchTableError, SQLAlchemyError

from .db_connection import (
    GENERATED_QUERY_IN_TRANSACTION,
    TRANSACTION_ENDED_BY_FAILURE,
    GeneratedQueryInTransactionError,
    PipeConnection,
    ReadOnlyUnavailableError,
    TransactionAbortedError,
    exec_as_written,
)
from .logins import write_refused
from .statements import _SEMI, _W, StatementError, _block_comment, _check_text, _lex, _skip_gap

# ============================================================================
# Transaction control sent as SQL
# ============================================================================

# The first words such a statement can have: a text that starts with another is given up there, so a long INSERT
# costs its first word
_TRANSACTION_STARTS = frozenset(('begin', 'start', 'commit', 'end', 'rollback', 'abort'))
_SQL_WORD = re.compile('[A-Za-z]+')

# MySQL's own gaps: -- is a comment only before a space or the end, # is one, and block comments do not nest. A
# comment that starts with /*! (MariaDB: /*M! too) is one the server runs
_MYSQL_GAP = re.compile(r'[ \t\n\r\f\v]+|--(?=[\x00-\x20]|\Z)[^\n]*|#[^\n]*')
_MYSQL_RUN_COMMENT = re.compile(r'/\*M?!\d*')

# The statements that start, commit or roll back a transaction on each dialect, as words; what the group holds is
# the options. Any dialect but these two is read as PostgreSQL
_PG_MODE = (
    '(?:isolation level (?:serializable|repeatable read|read committed|read uncommitted)'
    '|read only|read write|deferrable|not deferrable)'
)
_PG_END = '(?: work| transaction)?( and(?: no)? chain)?'
_MYSQL_MODE = '(?:with consistent snapshot|read only|read write)'
_MYSQL_END = '(?: work)?((?: and(?: no)? chain)?(?:(?: no)? release)?)'
_TRANSACTION_FORMS = {
    'postgresql': {
        'begin': f'(?:begin(?: work| transaction)?|start transaction)( {_PG_MODE}(?:(?: ,)? {_PG_MODE})*)?',
        'commit': f'(?:commit|end){_PG_END}',
        'rollback': f'(?:rollback|abort){_PG_END}',
    },
    'mysql': {
        'begin': f'(?:begin(?: work)?|start transaction( {_MYSQL_MODE}(?: , {_MYSQL_MODE})*)?)',
        'commit': f'commit{_MYSQL_END}',
        'rollback': f'rollback{_MYSQL_END}',
    },
    'sqlite': {
        'begin': 'begin( deferred| immediate| exclusive)?(?: transaction)?',
        'commit': '(?:commit|end)(?: transaction)?()',
        'rollback': 'rollback(?: transaction)?()',
    },
}
_TRANSACTION_FORMS['mariadb'] = _TRANSACTION_FORMS['mysql']

# What a form with options gets on a node's own connection, where begin, commit and rollback take none
_PLAIN_BEGIN = (
    'This database node starts a transaction with a plain BEGIN, or the begin tool: send that, then SET TRANSACTION '
    '... with execute as its first statement to set its modes. Nothing was sent.'
)
_PLAIN_END = (
    'This database node ends a transaction with a plain {verb}, or the {tool} tool: send that. Nothing was sent, and '
    'the transaction is as it was.'
)


def _transaction_text(sql: str, mysql: bool, nested: bool) -> Tuple[str, bool]:
    """Read a text that may start or end a transaction as its words, once from its start.

    Args:
        sql: The text.
        mysql: Whether its gaps and comments are MySQL's.
        nested: Whether block comments nest, as PostgreSQL's do.

    Returns:
        The words and commas in lower case, one space between them, and whether a comment MySQL runs holds any of
        the text; ``''`` for a text that holds anything else, or a second statement.

    Raises:
        StatementError: A comment never closes.
    """
    words: List[str] = []
    at, ended, ran, inside = 0, False, False, False
    while at < len(sql):
        if mysql:
            gap, run = _MYSQL_GAP.match(sql, at), _MYSQL_RUN_COMMENT.match(sql, at)
            if gap or run:
                ran, inside, at = ran or bool(run), inside or bool(run), (gap or run).end()
                continue
            if inside and sql.startswith('*/', at):
                inside, at = False, at + 2
                continue
            after = _block_comment(sql, at, nested) if sql.startswith('/*', at) else at
        else:
            after = _skip_gap(sql, at, nested)
        if after > at:
            at = after
            continue
        if sql[at] == ';':
            # PostgreSQL passes over empty statements on either side, MySQL only over those that follow
            if mysql and not words:
                return '', False
            ended, at = bool(words), at + 1
            continue
        word = _SQL_WORD.match(sql, at)
        text = word[0].lower() if word else sql[at]
        if ended or not (word or text == ',') or not (words or text in _TRANSACTION_STARTS):
            return '', False
        words.append(text)
        at += len(text)
    return ('', False) if inside else (' '.join(words), ran)


def transaction_control(sql: str, dialect: str) -> Optional[Tuple[str, bool]]:
    """Read a statement that starts, commits or rolls back a transaction, as its database reads it.

    Args:
        sql: What a caller sent with ``execute``.
        dialect: The database's SQLAlchemy dialect name.

    Returns:
        The tool it stands for (``begin``, ``commit`` or ``rollback``) and whether it is the plain form: no option,
        and nothing of it in a comment only some servers run. None for anything else, such as a text of several
        statements, a savepoint's statements, SET TRANSACTION, MariaDB's block (BEGIN NOT ATOMIC) and a text the
        database refuses (END on MySQL).
    """
    mysql = dialect in ('mysql', 'mariadb')
    try:
        text, ran = _transaction_text(sql, mysql, nested=not mysql and dialect != 'sqlite')
    except StatementError:
        return None
    for tool, form in _TRANSACTION_FORMS.get(dialect, _TRANSACTION_FORMS['postgresql']).items():
        match = re.fullmatch(form, text)
        if match:
            return tool, not (match[1] or ran)
    return None


# The first words of a statement that starts or ends a transaction on PostgreSQL; ROLLBACK and PREPARE are read on
_CONTROL_WORDS = frozenset(('begin', 'start', 'commit', 'end', 'abort'))

# CREATE FUNCTION or PROCEDURE, with OR REPLACE or without: a body of PostgreSQL 14 (BEGIN ATOMIC ... END) holds
# statements of its own, so a ; inside it ends no statement of the text. Only BEGIN ATOMIC opens one, as the
# server's grammar reads it: psql opens one at any BEGIN of the head, so a function named begin would hide the rest
_ROUTINE_HEADS = (('create', 'function'), ('create', 'procedure'))
_REPLACING_HEADS = (('create', 'or', 'replace', 'function'), ('create', 'or', 'replace', 'procedure'))

# What a text of several statements that would end the pipe's transaction gets, before anything is sent
_SEVERAL_WITH_AN_END = (
    'This text holds several statements, and one of them starts or ends a transaction: inside the transaction open '
    'on this pipe it would end that transaction, and the commit or rollback after it would keep or undo nothing. '
    'Send them one call each (a plain BEGIN, COMMIT or ROLLBACK does what its tool does). Nothing was sent, and the '
    'transaction is as it was.'
)


def _starts_or_ends(words: List[str]) -> bool:
    """Whether a statement's first words start or end a transaction: savepoint statements and SET TRANSACTION do not."""
    if words[:1] and words[0] in _CONTROL_WORDS:
        return True
    if words[:1] == ['rollback']:
        rest = words[2:] if words[1:2] in (['work'], ['transaction']) else words[1:]
        return rest[:1] != ['to']
    return words[:2] == ['prepare', 'transaction']


def several_with_an_end(sql: str, conforming: bool = True) -> bool:
    """Read a PostgreSQL text as the server splits it: several statements, one of which starts or ends a transaction?

    Statements are split at a ; outside strings, comments, dollar quotes and parentheses, and outside the body of a
    CREATE FUNCTION or PROCEDURE (BEGIN ATOMIC ... END, CASE ... END inside it), as the server splits them. The
    text is read as the server reads it with ``standard_conforming_strings`` as ``conforming`` says: on, its
    default, a backslash in a '' string is an ordinary character; off, it starts an escape.

    Args:
        sql: What a caller sent with ``execute``.
        conforming: The session's ``standard_conforming_strings``, True for on.

    Returns:
        True for more than one statement with such a statement among them. False otherwise, and for a text the
        scanner cannot read: PostgreSQL reads the whole of a text before it runs any of it, so one it cannot read
        runs nothing.
    """
    heads: List[List[str]] = []
    words: List[str] = []
    began, routine, depth, parens, last = False, False, 0, 0, ''
    try:
        _check_text(sql)
        for kind, start, end in _lex(sql, True, conforming=conforming):
            # A ; at the top of a statement ends it
            if kind == _SEMI:
                if began and not (depth or parens):
                    heads.append(words)
                    words, began, routine, depth, parens = [], False, False, 0, 0
                last = ''
                continue
            began = True
            if kind != _W:
                last = ''
                # Parentheses as psql counts them: a ) with none open closes nothing
                if sql[start:end] == '(':
                    parens += 1
                elif sql[start:end] == ')' and parens:
                    parens -= 1
                continue
            word = sql[start:end].lower()
            # The first four words: the statement's head
            if len(words) < 4:
                words.append(word)
                routine = routine or tuple(words[:2]) in _ROUTINE_HEADS or tuple(words) in _REPLACING_HEADS
            # Inside a routine's head, BEGIN ATOMIC opens its body, CASE within it another level, and END closes one.
            # A body holds no body of its own (the server refuses CREATE FUNCTION in one), so inside it BEGIN ATOMIC
            # is a column and its alias (SELECT begin atomic) and opens nothing
            if routine and not parens:
                if (word == 'atomic' and last == 'begin' and not depth) or (word == 'case' and depth):
                    depth += 1
                elif word == 'end' and depth:
                    depth -= 1
            last = word
    except StatementError:
        return False
    if began:
        heads.append(words)
    return len(heads) > 1 and any(_starts_or_ends(head) for head in heads)


# ============================================================================
# Errors
# ============================================================================


class DatabaseStatementError(RuntimeError):
    """The database refused a statement a session sent for it; the message is already the caller's to read.

    ``DoorSqlSession`` raises it for a refusal the door reports (``DoorQueryError`` of kind ``query`` or
    ``timeout``, or a transport failure), worded by the gateway as ``format_db_error`` words it: the driver's own
    sentence, without the statement or its values. The instance treats it as any database failure.
    """


class DatabaseBusyError(RuntimeError):
    """The door's server was too busy to take the request: it never ran, and any open transaction is unchanged.

    ``DoorSqlSession`` raises it for a ``DoorQueryError`` of kind ``busy`` (a commit or rollback, or another call,
    that waited out its turn behind the engine's other work). It is not a database failure and not a
    transaction error: nothing was sent to the database, so the same call may simply be tried again, and an open
    transaction is still open. The message is the gateway's sentence.
    """


class ResultOverflowError(DatabaseStatementError):
    """A generated query's result could not be read through the door: one page of it was over the gateway's cap.

    The door's cursor has no cap on a result's sum, so this is a single row (or a page the gateway cannot split)
    over 64 MiB. ``get_data`` answers it as a failed query, ``{valid: false, error: <this sentence>}``, never a
    raise; only ``DoorSqlSession.read`` raises it, so a node's own connection never does. The message is the
    gateway's sentence.
    """


class DoorRefusalError(ValueError):
    """The server refused the door's operation (scope, authorization, a limit); the message is its sentence.

    A refusal is written for the person who runs the pipe, so it reaches them as it is, on the tools and on the
    questions lane alike.
    """


def _isDbFailure(exc: BaseException) -> bool:
    """Return True when ``exc`` is a database failure this node should reformat.

    Three shapes, and the second is why this is a duck-test rather than an
    isinstance list:

    * a SQLAlchemy exception -- what every DBAPI dialect raises, and what
      carries the ``[SQL: ...]`` / ``[parameters: ...]`` tail
      ``_format_db_error`` exists to cut;
    * a plain ``Exception`` carrying ``.orig``. Not every dialect wraps: the
      ``clickhouse+native://`` connector the db_clickhouse node uses raises
      clickhouse-sqlalchemy's own ``DatabaseException``, an ordinary
      ``Exception`` subclass holding the driver's error in ``.orig``, and
      SQLAlchemy does not wrap a non-DBAPI exception. Duck-typed rather than
      imported because this shared base must not depend on any one node's
      driver, and ``.orig`` IS the shape being handled;
    * a ``DatabaseStatementError``: the door's database refused the statement
      (``ResultOverflowError`` included: a generated query's page over the
      gateway's cap).

    Everything else is False and its caller re-raises it untouched. The
    ``max_execute_rows`` overflow above all: it is a bare ``RuntimeError``
    whose wording and whose rollback callers and tests depend on.

    One predicate for every site that formats a database failure for the
    caller -- ``_executeRawQuery``, commit and rollback, ``_explain``,
    ``_executeSQLQuery`` and the insert lanes.
    """
    return isinstance(exc, (SQLAlchemyError, DatabaseStatementError)) or getattr(exc, 'orig', None) is not None


# ============================================================================
# The insert lane's rows: shared by both sessions
# ============================================================================


def _generated_primary_keys(table: SQLTable) -> set:
    """Return the lowercased primary-key columns the DATABASE fills in itself.

    Only reflected metadata is trusted. Binding NULL into a generated key is a
    not-null violation on Postgres (``id SERIAL NOT NULL``) and overrides a
    server default elsewhere, so a column this set names is never bound when
    the row does not carry a value for it.

    * ``table.autoincrement_column`` is SQLAlchemy's own resolution. It honours
      an ``autoincrement=True`` reflected from MySQL or PostgreSQL, and applies
      the ``'auto'`` rule -- a lone Integer primary key that is not a foreign
      key -- which is how SQLite's rowid alias is recognised.
    * A primary-key column with a ``server_default``, an ``Identity``, or an
      explicit ``autoincrement=True`` is generated whatever its type, which
      covers ``code TEXT PRIMARY KEY DEFAULT ...`` and ``GENERATED AS IDENTITY``.

    Everything else -- a composite key, a TEXT key with no default -- is the
    caller's to supply. A row that does not is NOT refused here: the column is
    left out of the INSERT and the database answers for it.

    That is deliberate, and it is the narrow reading of this function's own
    name. Reflection describes columns and not triggers, so "no default" is
    not the same as "nobody fills it in": a ``CHAR(36)`` / ``uuid`` primary key
    populated by a ``BEFORE INSERT`` trigger (the standard MySQL UUID idiom
    before 8.0.13, and the same shape on PostgreSQL) is indistinguishable here
    from a text key nobody supplies. Refusing the row before the transaction
    opened meant the trigger never ran, and on the answers lane -- where
    ``writeAnswers`` reduces any exception to one log line -- the whole batch
    disappeared silently. Omitting the
    column instead lets the trigger, or a default the reflection could not see,
    supply the value; where nothing does, the database refuses the row, its own
    message comes back through ``_format_db_error``, and the single transaction
    wrapping the batch rolls every run back, so nothing is half written.

    What this set still decides is what the node must NOT bind: a column in it
    is left out whether the row omits it or carries an explicit null, because
    binding NULL into a generated key is a not-null violation on Postgres
    (``id SERIAL NOT NULL``) and overrides a server default everywhere.

    The set this returns, together with the server-default / identity columns
    the insert lane reads off the reflected table, also decides how an explicit
    null reads: on any of those columns ``{'id': None}`` means "no value" and
    is left to the database, because the insert lane's caller is an upstream
    node emitting every schema key rather than a person choosing NULL. On a
    column with nothing behind it a supplied null is bound as given. The same
    set decides which columns a row may leave out entirely.

    The ``'auto'`` half of that rule is an approximation, and on SQLite it is
    measurably imperfect: ``id INT PRIMARY KEY``, ``id BIGINT PRIMARY KEY`` and
    ``id INTEGER PRIMARY KEY DESC`` all reflect as a lone Integer-affinity key
    and are treated as generated here, yet SQLite aliases none of them to the
    rowid, so an omitted key lands as NULL; conversely
    ``id INTEGER PRIMARY KEY REFERENCES parent(id)`` IS a rowid alias but the
    foreign key excludes it from ``'auto'``. That second case costs nothing now
    that an unreflected key is simply left out of the INSERT: SQLite still
    generates the rowid, and all it buys is SQLAlchemy's SAWarning.
    Both are SQLite-only: PostgreSQL and MySQL reflection set ``autoincrement``
    explicitly (from ``nextval``/Identity and from ``auto_increment``), so the
    resolution is exact for the engines the production nodes connect to, and no
    node in this repo runs on SQLite.
    """
    generated = set()
    autoincrement_column = table.autoincrement_column
    if autoincrement_column is not None:
        generated.add(autoincrement_column.name.lower())
    for column in table.primary_key.columns:
        if column.server_default is not None or column.identity is not None or column.autoincrement is True:
            generated.add(column.name.lower())
    return generated


def _prepare_value(value: Any) -> Any:
    """Convert complex Python types to SQL-compatible values.

    Args:
        value: One value of an incoming row.

    Returns:
        The value as the INSERT binds it.
    """
    if value is None:
        return None
    elif isinstance(value, (list, dict)):
        # Serialise composite types as JSON strings.
        return json.dumps(value)
    elif isinstance(value, bool):
        # Most SQL databases represent booleans as integer 0/1.
        return 1 if value else 0
    else:
        return value


def insert_values(
    items: Iterable[Any], columns: Iterable[str], db_filled: Set[str], pk_names: Set[str]
) -> List[Dict[str, Any]]:
    """Map the insert lane's rows onto the table's columns: what each row's INSERT binds.

    Both sessions build their INSERTs from this one rule; only how they learn the columns differs (a reflected
    table in the engine, the catalog through the door).

    Args:
        items: The incoming rows; one that is not an object is skipped.
        columns: The table's columns, as the database names them.
        db_filled: The lowercased columns the database fills in itself: generated primary keys, and anything
            carrying a server default or an identity.
        pk_names: The lowercased primary-key columns.

    Returns:
        One mapping per row, ``{column: value}``.
    """
    insert_rows: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue

        values: Dict[str, Any] = {}
        # Case-insensitive key lookup so 'UserName' maps to 'username'.
        item_lower_keys = {k.lower(): k for k in item.keys()}
        for colname in columns:
            lowered = colname.lower()
            original_key = item_lower_keys.get(lowered)
            if original_key is not None:
                supplied = item[original_key]
                if supplied is None and lowered in db_filled:
                    # An explicit null on a column the DATABASE owns means
                    # the same thing as omitting it. The caller on this lane
                    # is an upstream node, not a person: an LLM node or a
                    # JSON mapper emits every schema key, writing null for
                    # the ones it has no value for. Binding that NULL is a
                    # not-null violation on Postgres and a silent one, since
                    # `writeAnswers` only logs. (The `execute` tool is a
                    # different contract and is not affected: a person wrote
                    # that statement and their NULL is theirs.)
                    #
                    # The same column set as the omitted-column branch below,
                    # deliberately: generated keys AND server defaults /
                    # identities. Splitting the rule by nullability, or by
                    # key-ness, would make one emitted row land differently
                    # depending on a column attribute its sender cannot see.
                    continue
                # Supplied, including an explicit None on a column with
                # nothing behind it: the caller asked for NULL and gets NULL.
                values[colname] = _prepare_value(supplied)
            elif lowered in db_filled:
                # The database owns this column's value when the row omits
                # it -- a generated key, or a server default / identity.
                continue
            elif lowered in pk_names:
                # A primary key reflection does not show as generated, that
                # the row does not carry. This used to be a pre-flight
                # ValueError; it is an omission now. Reflection describes
                # columns, not triggers, so "no default" does not mean
                # "nobody fills it in" -- the standard pre-8.0.13 MySQL UUID
                # idiom is a CHAR(36) key filled by a BEFORE INSERT trigger,
                # which reflects exactly like a key nobody supplies, and
                # refusing the row meant the trigger never ran. Leaving the
                # column out lets it run. Binding NULL is still not the
                # alternative -- but not because a bound NULL defeats the
                # trigger: a BEFORE ROW trigger fires before the NOT NULL
                # check on PostgreSQL and on MySQL 5.7+, sees the NULL and
                # fills it. What an explicit NULL does override is a column
                # DEFAULT, and where no trigger exists it is a NOT NULL
                # violation. Omitting the column is the one shape that works
                # for a default, a trigger and a generated key alike, so the
                # choice is between omitting the column and refusing the row,
                # and refusing it is the database's call, not this node's.
                #
                # SQLAlchemy emits a SAWarning for exactly this shape ("is
                # marked as a member of the primary key ... and no explicit
                # value is passed"). It is correct to warn and wrong to
                # silence: the statement really does leave a key to the
                # database, which is the point. It goes out through Python's
                # `warnings` module -- stderr under the default filter, once
                # per distinct message per process, so once per table/column
                # per engine process -- and never reaches the tool response;
                # rocketlib does not route warnings through its logger.
                continue
            else:
                # Column in schema, no value in the row, no default behind
                # it — insert NULL.
                values[colname] = None
        insert_rows.append(values)
    return insert_rows


def contiguous_runs(rows: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """Group CONTIGUOUS rows that share a key set: each run is one multi-row INSERT.

    Rows whose mappings differ are not one executemany any more. Contiguous rather than gathered: a generated id
    follows insertion order, and reordering the batch would hand the caller ids in an order their rows never had.

    Args:
        rows: The mappings ``insert_values`` built.

    Returns:
        The runs, in order.
    """
    runs: List[List[Dict[str, Any]]] = []
    previous_keys = None
    for values in rows:
        keys = tuple(values)
        if keys != previous_keys:
            runs.append([])
            previous_keys = keys
        runs[-1].append(values)
    return runs


#: Moves a key's sequence up to a batch's highest own id; pg_sequence_last_value is NULL until the first nextval,
#: so nextval reads the real next id, and an id at or above the sequence's maximum leaves it alone
_SEQUENCE_CATCH_UP = text(
    'WITH own AS (SELECT CAST(pg_get_serial_sequence(quote_ident(:tab), :col) AS regclass) AS seq),'
    ' moved AS (SELECT seq, nextval(seq) AS next FROM own JOIN pg_sequence ON seqrelid = seq'
    " WHERE has_sequence_privilege(seq, 'UPDATE') AND has_sequence_privilege(seq, 'SELECT, USAGE')"
    ' AND :top < seqmax AND :top > COALESCE(pg_sequence_last_value(seq), 0))'
    ' SELECT setval(seq, :top) FROM moved WHERE next < :top'
)


def catch_up_sequences(conn: Any, table: SQLTable, rows: List[Dict[str, Any]], generated: Set[str]) -> None:
    """On PostgreSQL, move each generated key's sequence past the ids the batch bound itself.

    PostgreSQL does not advance a sequence for an explicit value, so a later row left to it would get an id a row
    already has. A sequence the role may not update, or whose maximum the batch's id reaches, is left as it was.

    Args:
        conn: The batch's connection, inside its unit of work.
        table: The reflected table.
        rows: The mappings ``insert_values`` built.
        generated: The lowercased primary-key columns the database fills in itself.
    """
    if conn.dialect.name != 'postgresql':
        return
    for column in table.primary_key.columns:
        if column.name.lower() not in generated or not isinstance(column.type, Integer):
            continue
        # PostgreSQL casts an id sent as text ("7") to the key's integer, so it counts too
        bound = [int(value) for value in (row.get(column.name) for row in rows) if str(value).strip().isdecimal()]
        if bound:
            conn.execute(_SEQUENCE_CATCH_UP, {'top': max(bound), 'tab': table.name, 'col': column.name})


# ============================================================================
# The interface
# ============================================================================


class SqlSession(ABC):
    """One pipe's session with its database: the only way ``DatabaseInstanceBase`` reaches it.

    Every method runs on this pipe's own session, and calls that arrive on one pipe at the same time run one after
    the other. Database failures raise what ``_isDbFailure`` recognises, worded by ``format_error``; R10's own
    exceptions (``db_connection``) keep their meaning on both sides.
    """

    @property
    @abstractmethod
    def database(self) -> str:
        """The name the schema tools report for the database (``get_schema``'s ``database``)."""

    @property
    @abstractmethod
    def in_transaction(self) -> bool:
        """Whether a transaction ``begin`` opened is open on this pipe; asked without reaching the database."""

    @abstractmethod
    def dialect(self) -> str:
        """Return the SQLAlchemy dialect name the database speaks (``postgresql``, ``sqlite``, ``mysql``, ...)."""

    def transaction_control(self, sql: str) -> Optional[Tuple[str, bool]]:
        """Read ``sql`` as a transaction's start or end (:func:`transaction_control`), as the database reads it.

        The default serves the database door, whose database speaks PostgreSQL or SQLite. The text is read both ways
        first, and the door is asked which it speaks (a request) only when the two readings differ, which takes a
        comment PostgreSQL nests and SQLite does not, or a line SQLite's comment runs on past a carriage return.

        Args:
            sql: What a caller sent with ``execute``.

        Returns:
            The tool it stands for and whether it is the plain form; None for anything else.
        """
        as_postgres, as_sqlite = transaction_control(sql, 'postgresql'), transaction_control(sql, 'sqlite')
        if as_postgres == as_sqlite:
            return as_postgres
        return transaction_control(sql, self.dialect())

    @abstractmethod
    def execute(self, sql: str, params: Optional[list], row_mode: str, max_rows: int) -> dict:
        """Run one raw statement: in the open transaction, or as a unit of its own.

        Args:
            sql: The statement, with ``$1..$n`` placeholders.
            params: Its positional values, or None.
            row_mode: ``'object'`` or ``'array'``.
            max_rows: The most rows the result may carry; past it the statement fails and its unit rolls back.

        Returns:
            ``{'rows': [...], 'affected_rows': N}``.
        """

    @abstractmethod
    def read(self, sql: str, max_rows: Optional[int] = None) -> List[dict]:
        """Run a generated SELECT read-only and time-limited, outside any transaction.

        Args:
            sql: The generated statement.
            max_rows: Read no more than this many rows (the caller asks for one past its limit to tell a cut
                result); None reads the whole result.

        Returns:
            One dict per row, at most ``max_rows``.

        Raises:
            GeneratedQueryInTransactionError: A transaction is open on this pipe; nothing is sent.
        """

    @abstractmethod
    def explain(self, sql: str) -> Tuple[bool, str]:
        """Ask the database to plan a generated query, read-only and outside any transaction.

        Args:
            sql: The generated statement.

        Returns:
            ``(True, '')`` when the database plans it, else ``(False, message)``.

        Raises:
            GeneratedQueryInTransactionError: A transaction is open on this pipe; nothing is sent.
        """

    @abstractmethod
    def schema(self, *, refresh: bool = False) -> Dict[str, Dict]:
        """Return the database's schema in ``_getDatabaseSchema``'s shape.

        Args:
            refresh: True to read it from the database again instead of the snapshot held.

        Returns:
            ``{table: {'columns': [(name, type)], 'primary_key': [...], 'foreign_keys': [...]}}``.
        """

    @abstractmethod
    def insert_rows(self, table: str, rows: List[Dict[str, Any]]) -> None:
        """Insert the insert lane's batch into ``table``, creating it from the batch's shape when it is missing.

        The batch is all-or-nothing: a unit of its own outside a transaction, a savepoint of the open one inside.
        Nothing else on the pipe runs between the table check, the CREATE and the INSERT.

        Args:
            table: The node's configured table.
            rows: The rows, at least one.

        Raises:
            RuntimeError: The table does not exist and could not be created, or the database refused the batch
                (``Insert into "<table>" failed: ...``).
            TransactionAbortedError: The pipe's transaction was already aborted; nothing runs in it.
        """

    @abstractmethod
    def begin(
        self, isolation: Optional[str] = None, read_only: Optional[bool] = None, deferrable: Optional[bool] = None
    ) -> None:
        """Open a transaction on this pipe; it lasts until ``finish`` or ``close``.

        Args:
            isolation: The transaction's isolation level (``read committed``, ``repeatable read``,
                ``serializable``); None for the database's default.
            read_only: True for a READ ONLY transaction.
            deferrable: True for DEFERRABLE.

        Raises:
            ValueError: A mode this session cannot set at begin.
        """

    @abstractmethod
    def finish(self, *, commit: bool) -> None:
        """Commit or roll back the transaction ``begin`` opened, with R10's refusals (``PipeConnection.finish``).

        Args:
            commit: True to commit, False to roll back.
        """

    @abstractmethod
    def close(self) -> None:
        """End the session; an open transaction is rolled back. Never raises: it runs as the pipe ends."""

    @abstractmethod
    def format_error(self, exc: BaseException) -> str:
        """Return a database failure's message for the caller: never the statement nor its values.

        Args:
            exc: A failure ``_isDbFailure`` recognises.

        Returns:
            The message.
        """


# ============================================================================
# The engine's own connection
# ============================================================================


class _TableNotCreated(Exception):
    """The insert lane's CREATE TABLE created nothing; raised to undo the work it ran in."""


class EngineSqlSession(SqlSession):
    """A pipe's session on R10's ``PipeConnection``: the node's own connection, opened by its first call.

    The statements are the ones ``DatabaseInstanceBase`` sent before the seam, on the same connection, under the
    same locks; only a BEGIN, COMMIT or ROLLBACK sent as SQL is not sent as it is (``execute``). The node's IGlobal (a
    ``DatabaseGlobalBase``) is shared by every caller of its configuration: it holds the engine, the reflected
    schema and the configured table's column map, and this session reads and publishes them as the instance did.
    """

    def __init__(self, glb: Any, *, transactional: bool = True) -> None:
        """Hold the node's IGlobal; nothing connects until the first call that needs the database.

        Args:
            glb: The node's ``DatabaseGlobalBase``.
            transactional: Whether the database has transactions and savepoints (False for ClickHouse).
        """
        self._glb = glb
        self._transactional = transactional
        self._pipe: Optional[PipeConnection] = None
        # Two tool calls on one pipe can both be the first to need the connection holder
        self._pipe_create = threading.Lock()

    # ------------------------------------------------------------------
    # The pipe's connection
    # ------------------------------------------------------------------

    @property
    def pipe_connection(self) -> PipeConnection:
        """This pipe's ``PipeConnection``, made on first use; it connects on its own first use.

        Lazy, so a call that never reaches the database (``get_schema``, ``dialect``) leaves the pipe holding no
        connection, and a binding whose ``beginInstance`` failed has none to leak.
        """
        pipe = self._pipe
        if pipe is not None:
            return pipe
        with self._pipe_create:
            if self._pipe is None:
                self._pipe = PipeConnection(self._glb.engine, transactional=self._transactional)
            return self._pipe

    def _reflect_lock(self) -> threading.Lock:
        """Return the node's reflection lock, or name the step that never ran.

        ``DatabaseGlobalBase.reflect_lock`` is ``None`` on the class and a real
        lock is created in ``beginGlobal``, so a global built without that
        lifecycle call -- a fixture using ``__new__``, or a subclass that
        overrides ``beginGlobal`` and forgets to chain up -- cannot silently
        share one lock across every node in the process. ``with None:`` already
        fails, but with "'NoneType' object does not support the context manager
        protocol", which names neither the attribute nor the call that creates
        it; on the answers lane ``writeAnswers`` reduces any exception to a
        single log line, which is precisely the quiet failure this avoids.

        Returns:
            The lock.

        Raises:
            RuntimeError: The global never ran ``beginGlobal``.
        """
        lock = self._glb.reflect_lock
        if lock is None:
            raise RuntimeError('reflect_lock is created in beginGlobal; this global never ran it')
        return lock

    # ------------------------------------------------------------------
    # SqlSession
    # ------------------------------------------------------------------

    @property
    def database(self) -> str:
        """The database the node's configuration names."""
        return self._glb.database

    @property
    def in_transaction(self) -> bool:
        """Read off the connection holder without making one: a pipe that has none has no transaction."""
        pipe = self._pipe
        return pipe is not None and pipe.in_transaction

    def dialect(self) -> str:
        """Return the engine's dialect name."""
        return self._glb.engine.dialect.name

    def transaction_control(self, sql: str) -> Optional[Tuple[str, bool]]:
        """Read ``sql`` as the engine's own dialect does."""
        return transaction_control(sql, self.dialect())

    def execute(self, sql: str, params: Optional[list], row_mode: str, max_rows: int) -> dict:
        """Run one raw statement on the pipe's connection (``PipeConnection.execute``).

        A BEGIN, COMMIT or ROLLBACK is the pipe's own begin or finish, as the database door reads it: sent as any
        other statement, BEGIN would be a unit of its own that ends at once, and what follows it would be saved
        statement by statement with nothing left for ROLLBACK to undo. On PostgreSQL, which runs every statement of
        a text, a text of several that starts or ends a transaction is refused while one is open on the pipe: its
        COMMIT would save the pipe's transaction, and the commit or rollback after it would answer for nothing. The
        text is read as the server reads it, by the session's ``standard_conforming_strings``.

        A statement naming a database the node's connection does not allow is refused before anything is sent
        (``DatabaseGlobalBase.check_databases``). On a connection that may not write it runs where the database
        refuses a write: a READ ONLY transaction on PostgreSQL, MySQL and MariaDB.

        Raises:
            ValueError: One of them with options, which begin and finish take none of, or such a text of several
                statements; nothing is sent.
            CredentialRefused: The connection may not write, and a transaction the database cannot make read only
                is open (``logins.write_refused``); nothing is sent.
        """
        self._glb.check_databases(sql)
        control = self.transaction_control(sql) if self._transactional else None
        if control is None:
            # Read under the pipe's lock, so no begin on another call lands between the reading and the send
            with self.pipe_connection.held():
                if self.in_transaction and self.dialect() == 'postgresql' and self._several_with_an_end(sql):
                    raise ValueError(_SEVERAL_WITH_AN_END)
                try:
                    return self.pipe_connection.execute(sql, params, row_mode, max_rows, read_only=self._read_only)
                except ReadOnlyUnavailableError:
                    raise write_refused(self._glb.connection) from None
        tool, plain = control
        if not plain:
            raise ValueError(_PLAIN_BEGIN if tool == 'begin' else _PLAIN_END.format(verb=tool.upper(), tool=tool))
        if tool == 'begin':
            self.begin()
        else:
            self.pipe_connection.finish(commit=tool == 'commit', as_sql=True)
        return {'rows': [], 'affected_rows': 0}

    def _several_with_an_end(self, sql: str) -> bool:
        """``several_with_an_end`` by the session's ``standard_conforming_strings``, read for each text.

        A caller can SET it off on the pipe, and then a backslash in a '' string is an escape, so where the strings
        end, and with them the statements, can differ. Only a text with a backslash can read differently; with the
        setting unknown it is read both ways.
        """
        if several_with_an_end(sql):
            return True
        if '\\' not in sql:
            return False
        if self.pipe_connection.parameter_status('standard_conforming_strings') == 'on':
            return False
        return several_with_an_end(sql, conforming=False)

    @property
    def _read_only(self) -> bool:
        """Whether the node's connection may not write (``DatabaseGlobalBase.may_write``)."""
        return getattr(self._glb, 'may_write', True) is False

    def read(self, sql: str, max_rows: Optional[int] = None) -> List[dict]:
        """Run a generated SELECT on the pipe's connection, read-only and time-limited (``read_only_connection``).

        Refused under the connection's lock while a transaction is open on it (``PipeConnection.generated``). With
        ``max_rows`` no more rows than that are taken from the result (``fetchmany``) before it is closed. A
        query that the database's own parse refuses (``DatabaseGlobalBase._generated_sql_refusal``) is not sent.

        Args:
            sql: The generated SQL.
            max_rows: Read no more than this many rows; None reads the whole result.

        Returns:
            One dict per row.

        Raises:
            DatabaseStatementError: The database's own parse refused the query; nothing else was sent.
            CredentialRefused: The query names a database the node's connection does not allow; nothing is sent.
        """
        # Step 0: a query naming a database the connection does not allow is refused before anything is sent
        self._glb.check_databases(sql)
        # Step 1: the connection generated queries run on, refused while a transaction is open on the pipe, made
        # read-only and time-limited for this one statement
        with self._generated() as conn, self._glb.read_only_connection(conn) as read_only:
            # Step 2: ClickHouse parses the query itself first, and a query its parse refuses is not sent
            refusal = self._glb._generated_sql_refusal(read_only, sql)
            if refusal:
                raise DatabaseStatementError(f'Generated query refused: {refusal}')
            # Step 3: the rows are read before the block ends and the read-only session is put back
            # Sent as written, never through text(), which reads a :name inside a literal as a bind; on
            # ClickHouse through the path that carries the block's readonly and time-limit settings
            result = exec_as_written(read_only, sql)
            rows = result.fetchall() if max_rows is None else result.fetchmany(max_rows)
            column_names = result.keys()
            result.close()
            return [dict(zip(column_names, row)) for row in rows]

    def explain(self, sql: str) -> Tuple[bool, str]:
        """Plan a generated query on the pipe's own connection, the one its query will run on (``_validateQuery``).

        A query naming a database the node's connection does not allow is not planned: the refusal is the answer,
        as a plan's error is, so the model can write it again.
        """
        try:
            self._glb.check_databases(sql)
        except CredentialRefused as refused:
            return False, str(refused)
        # Refused when a transaction is open on the pipe, so the plan never runs inside the caller's transaction
        with self._generated() as conn:
            return self._glb._validateQuery(conn, sql)

    @contextmanager
    def _generated(self) -> Iterator[Any]:
        """Yield the connection a generated query or its plan runs on; refused while a transaction is open.

        A node holding the connection's read-only login beside its write login (``DatabaseGlobalBase.read_engine``)
        reads on a connection of that login, opened for the query and closed after it. Any other runs on the
        pipe's own connection, under its lock (``PipeConnection.generated``).

        Yields:
            The connection.

        Raises:
            GeneratedQueryInTransactionError: A transaction begin opened is open on this pipe; nothing is sent.
            TransactionAbortedError: The pipe's last transaction ended in a failure that no rollback, commit or begin
                has acknowledged; nothing is sent.
        """
        read_engine = self._glb.read_engine
        if read_engine is None:
            with self.pipe_connection.generated() as conn:
                yield conn
            return
        # Read off the pipe without making one: SQL a model wrote never runs while the caller holds a transaction,
        # nor after one ended in a failure the caller has not acknowledged
        if self.in_transaction:
            raise GeneratedQueryInTransactionError(GENERATED_QUERY_IN_TRANSACTION)
        pipe = self._pipe
        if pipe is not None and pipe.ended_by_failure:
            raise TransactionAbortedError(TRANSACTION_ENDED_BY_FAILURE)
        with read_engine.connect() as conn:
            try:
                yield conn
            finally:
                # Whatever the block began implicitly ends with it
                conn.rollback()

    def schema(self, *, refresh: bool = False) -> Dict[str, Dict]:
        """Return the schema the IGlobal holds, or reflect it again and publish it for every caller.

        The schema is the database's, not a caller's, so it stays on the IGlobal that every caller of this
        configuration shares, and the refresh is made safe for them: reflection and publication run under the
        node's ``reflect_lock``, so one refresh runs at a time and none races another on the caches; the walk
        builds new maps and publishes each in a single assignment, so a reader holds the old map or the new one,
        never a half-built one. The walk reads through a connection the refresh opens for itself and closes when it
        is done, never the calling pipe's, so it reads committed state: DDL inside a caller's open transaction is
        not published to the other callers before it commits. The lock is per-IGlobal, not process-wide: the walk
        is unbounded network I/O (the engine sets no statement timeout), and the only state it guards is this
        node's own two caches.

        Publication is all-or-nothing: a walk that fails (a revoked grant, a lock timeout, a table dropped
        mid-walk, which SQLAlchemy raises as ``NoSuchTableError``) raises with neither cache touched, so the node
        keeps serving the schema it had.

        Args:
            refresh: True to reflect again.

        Returns:
            The schema; on a refresh, the one THIS call reflected, even when a later refresh already replaced it.
        """
        if not refresh:
            return self._glb.db_schema
        with self._reflect_lock():
            # The walk's own connection, closed (by NullPool, for real) the moment the walk ends
            with self._glb.engine.connect() as conn:
                refreshed = self._glb._getDatabaseSchema(conn)

            self._glb.db_schema = refreshed
            # `db_schema` is not the only start-up snapshot: `IGlobal.schema`
            # holds the configured table's column map, and the insert lane
            # iterates it to build every answers-lane INSERT. Leaving it alone
            # would make "refreshed" true for the LLM path and false for the
            # insert path -- a column added by the DDL that prompted this call
            # would still be skipped.
            #
            # It is REBUILT here rather than emptied. The walk above has already
            # read the configured table's columns, and emptying re-armed the
            # lazy rebuild at the top of the batch, which reflected the same
            # table a second time on the next batch. The value shape is exactly what
            # `_getTableSchema` publishes and the batch consumes --
            # `{name: (type, comment)}` -- with the comment slot empty, because
            # `_getDatabaseSchema` does not collect comments and the batch
            # only ever reads this map by key. A configured table the refresh
            # did not find (dropped, renamed, or never set) still publishes an
            # empty map, which is both what task start leaves behind and what
            # re-arms the lazy rebuild for a table that comes back.
            #
            # The rebind is atomic and happens under the same `reflect_lock`
            # the batch takes across its check, its rebuild and the snapshot
            # it builds the batch from, so a concurrent insert reads either the
            # old map or this one, never a half-built one.
            #
            # The rebuilt map is a plain reflection, so it carries what DDL has
            # added since the map `_createTableFromData` returned. Changing what the INSERT carries is the POINT of the
            # invalidation -- a column added by the DDL that prompted this call
            # is exactly what the next insert should start populating. The
            # database still fills in what it owns either way: the batch
            # leaves out any generated primary-key, server-default or identity
            # column the rows do NOT supply (and any other primary key they do
            # not carry).
            table_info = refreshed.get(self._glb.table)
            self._glb.schema = {name: (col_type, '') for name, col_type in table_info['columns']} if table_info else {}
        return refreshed

    def begin(
        self, isolation: Optional[str] = None, read_only: Optional[bool] = None, deferrable: Optional[bool] = None
    ) -> None:
        """Open a transaction on the pipe's connection (``PipeConnection.begin``).

        The node's own connection takes the transaction's modes in its own words, as its first execute (``SET
        TRANSACTION ISOLATION LEVEL ...``), so begin names none here. On a connection that may not write, MySQL and
        MariaDB open it READ ONLY (``PipeConnection.begin``).

        Raises:
            ValueError: A mode was named, in words saying how to set it.
        """
        if isolation is not None or read_only is not None or deferrable is not None:
            raise ValueError(
                'begin on this database takes no transaction mode: send SET TRANSACTION ISOLATION LEVEL ... (or '
                'READ ONLY) with execute as the first statement of the transaction.'
            )
        self.pipe_connection.begin(read_only=self._read_only)

    def finish(self, *, commit: bool) -> None:
        """Commit or roll back the pipe's transaction (``PipeConnection.finish``)."""
        self.pipe_connection.finish(commit=commit)

    def close(self) -> None:
        """Close the pipe's connection; a transaction still open on it is rolled back. Never raises."""
        # The session lets go of the holder first, so nothing can reach it once the close begins; PipeConnection.close
        # waits for a statement in flight and swallows a failing close
        pipe, self._pipe = self._pipe, None
        if pipe is not None:
            pipe.close()

    def format_error(self, exc: BaseException) -> str:
        """Word a database failure as the node does (``_format_db_error``, which a node may override)."""
        return self._glb._format_db_error(exc)

    # ------------------------------------------------------------------
    # The insert lane
    # ------------------------------------------------------------------

    def insert_rows(self, table: str, rows: List[Dict[str, Any]]) -> None:
        """Insert rows into the node's table on this pipe's connection, auto-creating it if needed.

        Outside a transaction the batch is a unit of its own, committed when every row of it is in. Inside the
        pipe's open transaction it joins it: the rows are part of the transaction (gone if the caller rolls it
        back), and the batch runs in a savepoint, so a row the database refuses undoes the batch alone, as far as
        the database can roll it back (a table that does not roll back, such as MySQL's MyISAM, keeps a write). A
        missing table is then created inside the transaction too, where DDL is transactional (PostgreSQL,
        SQLite); where DDL would commit the caller's transaction (MySQL, MariaDB) it is created on a connection
        of the node's own, committed by itself. The shared column map is published from committed state only:
        never from a table or a column the caller's open transaction alone can see.

        The batch holds the pipe's connection from its table check to its insert (``PipeConnection.held``): another
        call on the pipe (a ``begin``, an ``ALTER TABLE``, a commit) lands before the batch or after it, never
        between the column read, the reflection the statement is built from and the insert.

        Args:
            table: The node's configured table (``IGlobal.table``), whose column map the IGlobal publishes.
            rows: The rows, at least one.
        """
        # The pipe's connection, held across every step of the batch, so the columns the batch binds are the
        # columns of the table its statement meets on this pipe
        db = self.pipe_connection
        with db.held():
            self._insert_batch(db, table, rows)

    def _create_table(
        self, db: PipeConnection, table: str, items: List[Dict[str, Any]]
    ) -> Optional[Dict[str, Tuple[str, str]]]:
        """Create the configured table from the batch's shape when it does not exist yet.

        - Outside a transaction the check and the DDL are one unit of the pipe's own, committed before the new
          column map is published to every caller of this configuration. It is published under the reflection
          lock, and only over the map that was published before the DDL: when another caller published one since
          (a ``refresh_schema``, whose walk may have read the table before the DDL or after it), the map is emptied
          instead, and the batch rebuilds it from the table as it is.
        - Inside the pipe's open transaction the check sees the transaction's own tables (one it created counts).
          Where DDL is transactional (PostgreSQL, SQLite) the table is created inside the transaction, in a
          savepoint, and its map is returned for this batch alone: the table is the transaction's until it
          commits and goes if it is rolled back, so it is never published. Where DDL would commit the caller's
          transaction (MySQL, MariaDB) the table is created on a connection of the node's own, committed by
          itself, and its map is published.
        - A CREATE TABLE that fails because the table exists by then (another pipe of this configuration created it
          after this batch looked) is no failure: the batch inserts into that table with the columns read from it,
          and publishes nothing, since it created nothing.

        Whether a transaction is open is read inside the work, under the pipe connection's lock: a ``begin`` from
        another thread lands either before the work (which then joins it) or after it, never between the read and
        the DDL.

        Args:
            db: The pipe's connection.
            table: The table.
            items: The batch, whose rows decide the columns and their types.

        Returns:
            The column map for this batch alone: of the new table when it was created inside the caller's
            transaction, or of the table another pipe created after this batch looked. None when the table already
            existed or its map was published.

        Raises:
            RuntimeError: The table does not exist and could not be created.
        """
        glb = self._glb
        try:
            with db.work() as conn:
                # Step 1: whether this work joined a transaction, read where the work runs; then a table that
                # exists, as this pipe's work sees it, needs nothing
                joined = db.joins_transaction
                if glb._tableExists(conn, table):
                    return None
                debug(f'Table "{table}" does not exist. Creating it from data structure...')

                # Step 2: the map published before the DDL, which alone the new map may replace (step 6); then the
                # DDL runs where it leaves the caller's transaction as it was: on a connection of the node's own
                # where it would commit that transaction, otherwise in the work opened above
                published = glb.schema
                in_transaction = joined and not glb._ddl_ends_transaction(conn)
                if joined and not in_transaction:
                    with glb.engine.connect() as own:
                        created = glb._createTableFromData(own, table, items)
                        if created is not None:
                            own.commit()
                else:
                    created = glb._createTableFromData(conn, table, items)

                # Step 3: a CREATE that created nothing undoes the work begun above (on PostgreSQL its failure
                # aborted that work)
                if created is None:
                    raise _TableNotCreated()
        except _TableNotCreated:
            # Step 4: the table may exist all the same, created by another pipe after this one looked: its columns
            # are read here, after the failed work was undone and inside the caller's transaction when one is open,
            # and bound by this batch alone; a table that still does not exist fails the batch
            with db.discarded() as conn:
                columns = glb._getTableSchema(conn, table, publish=False)
            if not columns:
                error(f'Failed to create table "{table}". Please create it manually before running the pipeline.')
                raise RuntimeError(f'Table "{table}" does not exist and could not be created automatically.') from None
            return {name: (col_type, '') for name, col_type in columns}

        # Step 5: a table the caller's transaction holds keeps its map to this batch
        if in_transaction:
            return created
        # Step 6: a committed one is published in one assignment, under the lock refresh_schema publishes under,
        # unless a map was published since the DDL. Such a map may come from a walk that read the table after the
        # DDL, or from one that read it before (the table dropped and created again meanwhile) and published after,
        # and the two cannot be told apart; the map is emptied instead, so this batch's rebuild in _insert_batch
        # reads the table as it is now, after the DDL and any change made since
        with self._reflect_lock():
            glb.schema = created if glb.schema is published else {}
        debug(f'Successfully created table "{table}" from data structure.')
        return None

    def _insert_batch(self, db: PipeConnection, table_name: str, items: List[Dict[str, Any]]) -> None:
        """Insert one batch of rows on the pipe's connection, which the caller holds across every step of it.

        Each scope below still reads whether a transaction is open where it acts on the answer; with the pipe
        held, only a ``begin`` that landed before the batch can be one it sees.

        Args:
            db: The pipe's connection, held by the caller (``PipeConnection.held``).
            table_name: The table.
            items: The rows, at least one.

        Raises:
            TransactionAbortedError: The pipe's transaction was already aborted; nothing runs in it.
        """
        glb = self._glb
        # Auto-create the table from the incoming data shape if it doesn't
        # exist. Outside a transaction the DDL is a unit of its own, committed
        # before the column map that names the table is published to the other
        # callers; inside one the check sees the transaction's own tables, and
        # a table created in it keeps its map to this batch
        batch_schema = self._create_table(db, table_name, items)

        # Fetch the schema if it wasn't populated at startup (e.g. the table
        # was just created above, or beginGlobal found no table), then take a
        # private snapshot to build this batch from.
        #
        # The check, the rebuild and the snapshot are one critical section.
        # The map is empty at task start, after `beginGlobal` found no table,
        # after a `refresh_schema` whose walk did not find the configured
        # table, and after an auto-create another publish overtook (above),
        # so at runtime a second insert can arrive while the first is
        # reflecting, and the state it would observe is wrong: a map still
        # being built silently drops the columns not yet added.
        #
        # What the snapshot buys is one map for the whole batch. Both parts of
        # that matter and they are different: binding it to a local is what
        # stops a `refresh_schema` arriving mid-batch from swapping the map the
        # per-row loop below is walking (every publisher REBINDS
        # `IGlobal.schema` -- `_getTableSchema`, and the auto-create above with
        # the map `_createTableFromData` returns, both assign a map that is
        # already whole, so nothing mutates the live one
        # in place today), and copying it is what keeps that true if a future
        # publisher ever fills a map in place again, which is exactly the bug
        # both publishers were fixed for. The copy is a handful of tuples.
        #
        # Every batch takes the lock, even the common case where the map is
        # already built and the body is one falsy test. The trade-off is
        # deliberate: an uncontended acquire is a few hundred nanoseconds
        # against an insert that is about to do network I/O, and the two
        # cheaper shapes both cost correctness. A check-then-lock fast path has
        # to read `IGlobal.schema` once into a local and snapshot THAT -- read
        # it twice and a `refresh_schema` landing between the two hands this
        # batch an empty map -- which is a second code path pinned by no test.
        # `reflect_lock` is per-IGlobal, so the only thing this batch can queue
        # behind is this node's own refresh or rebuild, which it genuinely must
        # not read past. It queues holding its own pipe (`insert_rows` holds it
        # across the batch), so that pipe's other calls wait with it; the lock
        # is always taken inside a held pipe, never around one, and a refresh
        # never waits for a pipe, so neither can wait on the other.
        #
        # The lock is released before the Table reflection and before the
        # INSERT. Neither reads `IGlobal.schema` and both are slow.
        #
        # A table the caller's open transaction created, or one another pipe
        # created after this batch looked, brought its own map (`batch_schema`),
        # never published; nothing is read for it here.
        #
        # Inside the caller's transaction the batch binds the columns the
        # transaction sees, read through this pipe's connection, whatever the
        # shared map holds: a column the transaction added (ALTER TABLE before
        # the insert) is in no committed map, and a refresh reads through a
        # connection of its own, so the shared map would drop the row's value
        # for it. That read publishes nothing.
        #
        # Whether a transaction is open is read inside the read's own scope,
        # under the pipe connection's lock, and that one answer decides both
        # whether to read and whether to publish: a begin that landed before
        # the batch (and a table change made in it) is seen here, so the
        # transaction's uncommitted columns never reach the shared map. The
        # pipe is held from here to the insert, so the transaction cannot
        # begin, end or change the table between this read and the INSERT.
        with self._reflect_lock():
            if batch_schema is None:
                with db.discarded() as conn:
                    in_transaction = db.joins_transaction
                    if in_transaction or not glb.schema:
                        # `_getTableSchema` publishes the map it builds, in one
                        # assignment once the walk is complete, and returns the
                        # same columns as pairs; inside a transaction it reads
                        # what the transaction sees and publishes nothing, so
                        # the shared map is only ever committed state, and this
                        # batch takes the map it read.
                        rebuilt = glb._getTableSchema(conn, table_name, publish=not in_transaction)
                        if not rebuilt:
                            error(f'Unable to retrieve schema for table "{table_name}"')
                            raise RuntimeError(f'Table "{table_name}" schema could not be retrieved.')
                        if in_transaction:
                            batch_schema = {name: (col_type, '') for name, col_type in rebuilt}
            schema = dict(batch_schema if batch_schema is not None else glb.schema)

        # Reflect the live table definition so SQLAlchemy knows the exact
        # column set and types when building the INSERT statement, through this
        # pipe's connection (the read it begins ends with the block; inside a
        # transaction it sees the transaction's tables and leaves it as it was).
        # No call on the pipe runs between the column read above, this
        # reflection and the INSERT: the batch holds the pipe across all three.
        try:
            with db.discarded() as conn:
                table = SQLTable(table_name, MetaData(), autoload_with=conn)
        except NoSuchTableError:
            error(
                f'Table "{table_name}" does not exist in database "{glb.database}". Please create it manually before running the pipeline.'
            )
            raise

        # Columns the database fills in itself must not be bound, whether the
        # row omits them or carries an explicit null for them (`insert_values`).
        # Postgres renders `Column('id', Integer, primary_key=True,
        # autoincrement=True)` as `id SERIAL NOT NULL`; a `created_at
        # timestamptz NOT NULL DEFAULT now()` behaves the same way.
        #
        # The map `_createTableFromData` returns and any map built by
        # reflection -- `beginGlobal` for a table that already existed, a
        # refresh's own rebuild, or the lazy rebuild above -- carry every
        # column the table has, the generated key included. A column added
        # by DDL is one the next insert should populate. What must NOT
        # reach it is a NULL bound into a column the database owns, so both
        # kinds are read off the reflected table and skipped: generated
        # primary keys, and anything carrying a server default or an identity.
        db_filled = _generated_primary_keys(table) | {
            column.name.lower()
            for column in table.columns
            if column.server_default is not None or column.identity is not None
        }
        pk_names = {column.name.lower() for column in table.primary_key.columns}

        # Nothing here refuses a row: the node decides only what it must not
        # BIND, and the database decides what it will accept. Every run of the
        # batch shares one unit of work below, so a row the database refuses
        # rolls the whole batch back, as far as the database can (a table that
        # does not roll back keeps a write).
        rows = insert_values(items, schema.keys(), db_filled, pk_names)

        if not rows:
            debug('No records to insert.')
            return
        runs = contiguous_runs(rows)
        try:
            # Every run shares one piece of work on this pipe's connection (a unit of its own, or a savepoint of
            # the open transaction), so the batch rolls back as one, as a single executemany did
            with db.work() as conn:
                for run in runs:
                    if run[0]:
                        conn.execute(insert(table), run)
                        continue
                    # Nothing left to bind: every column of these rows is
                    # the database's to fill -- generated, defaulted, or a
                    # key this node declines to guess at. Handing the
                    # statement no values at all lets SQLAlchemy render the
                    # dialect's own form (`DEFAULT VALUES` on PostgreSQL and
                    # SQLite, `() VALUES ()` on MySQL) instead of binding
                    # NULL into a column the database was about to fill.
                    for _ in run:
                        conn.execute(insert(table))
                catch_up_sequences(conn, table, rows, _generated_primary_keys(table))
            debug(f"Inserted {len(rows)} records into '{table_name}' in {len(runs)} run(s).")
        except Exception as e:
            # The work has already rolled back every run of the batch, as far
            # as the database can roll it back (a table that does not roll
            # back, such as MySQL's MyISAM, keeps what was written), and inside
            # a transaction only the batch: the caller's earlier writes stay.
            # The full exception -- statement echo and bound values included --
            # goes to the server log, and the caller gets the driver's own
            # sentence through the same formatter the `execute` tool uses: a
            # key nothing fills in fails HERE, and "NOT NULL constraint failed:
            # codes.code" is what says so. A failure that is not a database
            # failure is re-raised untouched.
            error(f'Error inserting data into "{table_name}": {e}')
            if not _isDbFailure(e):
                raise
            # `from None` keeps the driver traceback out of the message.
            raise RuntimeError(f'Insert into "{table_name}" failed: {self.format_error(e)}') from None
