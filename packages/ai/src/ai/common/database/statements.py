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

r"""
One statement per call: the database door's statement scanner, its rules, and the text it sends (R7, review A3).

The door sends a node's SQL over psycopg2, which has only PostgreSQL's simple
query protocol: one ``Query`` message may carry any number of statements, and
the server runs them all. So the door's bounds (the ``SET LOCAL`` time limit,
the READ ONLY transaction of a read) would hold only until a ``;`` in the
node's text ended them. This module is the boundary that stops that: every
database door path (execute, read, explain, cursor) takes exactly one
statement, judged here before anything is sent, and the text that finally
goes on the wire, its values in place, is judged again
(:func:`one_wire_statement`).

It is self-contained (the standard library only, no SQLAlchemy, no driver):
the doors and R10's customer-database connections share it. They use it
differently. A door judges every statement, with values or without. R10's
connection to a customer's OWN database (db_connection.PipeConnection)
judges only what it binds: a statement sent with values is read as exactly
one statement whose wire text adds nothing outside the values (the check
only, no rules), while a statement without values, which carries nothing
of anyone else's, is sent as written, as it always was: there, more than
one statement in one call is the customer's own business.

The scanner
===========

It reads the text by PostgreSQL's own LEXICAL rules (``src/backend/parser/scan.l``),
the way psql's scanner splits statements, never by a regex over the text, and
it FAILS CLOSED: what it does not fully understand is refused, never guessed.
Every refusal is text PostgreSQL itself rejects, or text the scanner cannot
read for certain.

- A statement is at most :data:`MAX_STATEMENT_CHARS` characters; a longer one
  is refused, naming the limit, before it is scanned.
- Whitespace is space, tab, newline, carriage return, form feed and vertical
  tab (PostgreSQL 16 and later read a vertical tab as whitespace).
- ``--`` starts a comment that runs to the next newline (``\n`` or ``\r``).
- ``/*`` starts a comment that ends at its matching ``*/``. On PostgreSQL
  block comments nest; on SQLite (``dialect='sqlite'``) they do not, as
  SQLite's own tokenizer reads them. An unterminated one is refused.
- ``'...'`` is a string; ``''`` inside it is one quote. A backslash in it is
  an ordinary character: that is PostgreSQL's ``standard_conforming_strings
  = on``, which the door pins (``SET LOCAL standard_conforming_strings = on``
  first in every transaction it runs), so the server reads the string as the
  scanner does. ``B'...'``, ``X'...'``, ``N'...'`` and ``U&'...'`` are read the
  same way (a backslash in a ``U&`` string is a Unicode escape of the VALUE,
  never a quote, so it cannot move the string's end).
- ``E'...'`` is a string whose backslash takes the next character with it,
  whatever it is (``\'`` and ``\\`` among them), as scan.l's ``xeescape``
  does: ``\%``, ``\_``, ``\a`` are that character. A ``\u`` short of four hex
  digits or a ``\U`` short of eight is refused, as PostgreSQL refuses it
  ("invalid Unicode escape").
- Two strings separated only by whitespace that holds a newline (and ``--``
  comments) are one string, the second read in the FIRST one's mode (scan.l's
  ``xqs`` state): ``E'a'`` + newline + ``'\''`` continues the E string.
- ``$tag$...$tag$`` is a dollar-quoted string; a tag is an identifier that
  does not start with a digit (non-ASCII letters included), or empty
  (``$$``). A ``$`` followed by digits is a placeholder (``$1``); one followed
  directly by an identifier character (``$1a``) is refused, as PostgreSQL 15
  and later refuse it. A ``$`` that opens neither, or a dollar quote that
  never closes, is refused.
- An identifier is a letter, ``_`` or any non-ASCII character, then those,
  digits and ``$``: so ``a$b$`` is ONE identifier, never the start of a dollar
  quote. ``"..."`` is a quoted identifier, ``""`` inside it one quote; an
  empty one is refused. ``U&"..."`` (an identifier spelled with Unicode
  escapes, with an optional ``UESCAPE 'c'``) is read and its name decoded; an
  escape PostgreSQL would refuse is refused.
- A number (``1``, ``1.5``, ``.5e-3``, ``0x1F``, ``1_000``) ends where
  PostgreSQL's number rules end it; letters right after it (``1and``,
  ``1OFFSET``) start a word, as PostgreSQL before 15 read them (15 and later
  refuse some of these themselves). Nothing a number is followed by can open
  or hide a string, a comment or a ``;``.
- ``;`` outside all of these ends a statement. A statement holding no token
  (``;;``, a trailing ``;``, only comments) is no statement.
- Refused outright: a NUL character, text that is not valid Unicode (a lone
  surrogate, which has no UTF-8 encoding), and any character outside the
  ones above (a backslash outside a string, ``{``, ``}``).

The scanner is linear in the text and keeps its tokens compact (a kind byte
and two offsets each; a token's text is read from the statement when a rule
asks for it), so the largest statement costs a few bytes per token.

SQLite reads the same text through this scanner (with non-nesting comments).
Where the two languages differ, the scanner sees MORE code than SQLite does,
never less (a ``[a;b]`` or a backtick identifier holding ``;`` is split, a
``--`` comment ends at ``\r`` too), so the difference refuses a statement,
never hides one; and sqlite3's own rule is the second line: ``execute``
refuses text with a second statement ("You can only execute one statement at
a time").

The text the driver gets
========================

The node's ``$1..$n`` placeholders are bound by :func:`driver_sql`, from the
scanner's own PARAM tokens, so a placeholder inside a string, a dollar quote,
a quoted identifier or a comment is never one, and nothing else in the text is
read as a placeholder:

- PostgreSQL (psycopg2, which interpolates values on the client): each
  placeholder becomes ``%(pN)s`` and every other ``%`` in the text, inside
  strings and comments too (psycopg2 reads the whole text), becomes ``%%``;
  text with no placeholder is sent with no parameters at all, as written.
- SQLite (sqlite3, which binds on the server): each placeholder becomes
  ``?``, its value in the tuple in the same order.

Never SQLAlchemy's ``text()``, which takes ``:name`` anywhere (inside a string,
a comment or a quoted identifier) for a bind of its own. Then
:func:`one_wire_statement` scans the text exactly as the driver sends it
(psycopg2's ``mogrify``; SQLite's text): it must be one statement with the
same first keyword, else nothing is sent.

How a PostgreSQL statement's rows are read (review A5)
======================================================

:func:`row_route` says, from the statement's grammar, how the door bounds what
a statement returns, on every path (execute, read, cursor; on a read the
READ ONLY transaction refuses whatever writes):

- :data:`ROWS_CURSOR`: ``DECLARE ... CURSOR FOR`` the statement (psycopg2's
  named cursor), so its rows stay in the database until asked for. What
  ``DECLARE`` does not take is no query, and is refused. Every statement no
  other route claims comes here: a query in any spelling (a parenthesised
  SELECT, a UNION of them, ``FOR UPDATE``, an alias named ``update`` or
  ``into``), and anything the scanner does not place, so nothing unknown is
  ever read whole.
- :data:`ROWS_RETURNING`: ``INSERT``, ``UPDATE``, ``DELETE`` or ``MERGE`` with
  a ``RETURNING`` clause (or a query beside a data-modifying ``WITH``), which
  ``DECLARE`` refuses: read as ``WITH rr_returning AS (<it>) SELECT * FROM
  rr_returning LIMIT <cap + 1>`` (:func:`returning_statement`), its own
  ``WITH`` list kept in front. A data-modifying statement in ``WITH`` always
  runs to its end whatever the outer query reads (PostgreSQL, "WITH queries",
  data-modifying statements), so what it changes is what it changed before;
  libpq holds at most cap + 1 rows of it. Where the relation's rules keep
  PostgreSQL from running it inside WITH, the database door sends it again
  unwrapped, its one unbounded case.
- :data:`ROWS_FETCH`: a FETCH from a cursor the node declared itself: a count
  or ALL becomes ``FETCH FORWARD|BACKWARD <min(n, cap + 1)>``
  (:func:`fetch_statement`); a direction that moves one row is sent as it is.
- :data:`ROWS_NONE`: a statement the grammar gives no rows (DML without
  RETURNING, DDL, SET, MOVE, a ``SELECT ... INTO``) or one row of a utility
  (``SHOW``, ``CALL``, an ``EXPLAIN``'s plan): sent as it is. EXECUTE of a
  prepared statement is refused (:data:`EXECUTE_REFUSED`); were it allowed it
  would come here, unbounded.

The rules
=========

:func:`refuse_statement` refuses, by the statement's first keywords (read from
the tokens, case-insensitive, after comments; a quoted identifier is never a
keyword), on EVERY path:

- the statements that end or open a transaction: ``COMMIT``, ``ROLLBACK``,
  ``END``, ``ABORT``, ``BEGIN``, ``START TRANSACTION``, ``PREPARE
  TRANSACTION``, ``COMMIT PREPARED``, ``ROLLBACK PREPARED``;
- the statements that change the door's bounds: ``SET`` (plain, ``SESSION``
  or ``LOCAL``) or ``RESET`` of any setting in :data:`BOUND_SETTINGS`,
  ``SET SESSION AUTHORIZATION``, ``SET SESSION CHARACTERISTICS``, ``SET
  ROLE``, ``SET TRANSACTION``, ``SET NAMES``, ``RESET ALL``, ``RESET
  SESSION AUTHORIZATION``, ``RESET ROLE`` and ``DISCARD``. A custom setting
  (a dotted name, ``myapp.x``, even ``statement_timeout.x``) is no bound;
- ``SAVEPOINT``, ``RELEASE`` and ``ROLLBACK TO`` outside the door's own
  transaction (inside one, on ``execute``, R10's ``PipeConnection`` maps them
  onto its managed savepoints);
- a call of a session-level advisory-lock function
  (:data:`SESSION_ADVISORY_LOCKS`), matched as a name token followed by
  ``(``, with or without ``pg_catalog.``: such a lock outlives the
  transaction, and under a transaction pooler it stays on a server connection
  the next client gets. The transaction-level forms (``pg_advisory_xact_lock``
  ...) end with the transaction and stay allowed.

and on the read, explain and cursor paths also ``SAVEPOINT``, ``RELEASE``,
``ROLLBACK TO``, ``CALL`` and ``DO``; and, while :data:`EXECUTE_REFUSED` holds, ``EXECUTE``
of a prepared statement on every path. Each refusal is a ``ValueError`` whose
words name the rule.

What a DO block or a volatile function can still do in a read
=============================================================

A read (and an explain, and a cursor) runs as one statement inside the door's
own READ ONLY transaction block, which is always rolled back. What a function
or a DO block (the latter on execute only) can still do there rests on these
PostgreSQL facts:

- Writes are refused by the server. In a READ ONLY transaction PostgreSQL
  refuses INSERT, UPDATE, DELETE, MERGE and COPY FROM on any table that is not
  temporary, every CREATE, ALTER and DROP, COMMENT, GRANT, REVOKE, TRUNCATE,
  nextval and setval, and EXPLAIN ANALYZE or EXECUTE of any of those ("cannot
  execute ... in a read-only transaction"), whether a statement, a function
  body or a DO block sends them. What it allows (a temporary table's rows, a
  queued NOTIFY) ends with the read's rollback.
- A transaction cannot be ended from inside. COMMIT or ROLLBACK inside a DO
  block or a procedure fails with "invalid transaction termination" whenever
  the DO or CALL runs inside a transaction block, and the door always runs
  inside one: psycopg2 sends BEGIN before the first statement of every
  transaction (the door never sets autocommit), and SQLAlchemy's unit and the
  door's ``begin`` are that transaction.
- A session setting can be changed, but not the door's bounds.
  ``set_config(name, value, false)`` changes a setting for the session
  (``set_config(..., true)`` for the transaction); in a read, which is rolled
  back, both are undone with it (PostgreSQL reverts a setting changed in a
  transaction that aborts or rolls back). In a committed execute a session
  value outlives the transaction, but the door sends ``SET LOCAL`` of its
  bounds (``standard_conforming_strings``, ``client_encoding``,
  ``statement_timeout``, and ``transaction_read_only`` for a read) at the
  start of every transaction it runs and before every statement of the node's
  own transaction, and a ``SET LOCAL`` value overrides the session's for the
  rest of that transaction. PgBouncer pools server connections per (database,
  user) pair, so a leaked session value reaches only later sessions of the
  same database user: the same tenant's own.
"""

from __future__ import annotations

import re
from array import array
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Iterator, List, Optional, Sequence, Tuple

# ==== Token kinds ============================================================

#: An unquoted identifier or keyword; its text is ASCII lower-cased, as PostgreSQL folds it.
WORD = 'word'
#: A double-quoted identifier (``"..."`` or ``U&"..."``); its text is the name, unescaped.
QUOTED = 'quoted'
#: A string of any quoting form (plain, E, B, X, N, U&, dollar-quoted); its text is never kept.
STRING = 'string'
#: A number.
NUMBER = 'number'
#: A placeholder ``$n``.
PARAM = 'param'
#: One punctuation or operator character.
PUNCT = 'punct'
#: A ``;`` outside every string, identifier and comment: the end of a statement.
SEMICOLON = 'semicolon'

#: The kinds by their compact code (a token is stored as its code and two offsets).
_KINDS = (WORD, QUOTED, STRING, NUMBER, PARAM, PUNCT, SEMICOLON)
_W, _Q, _S, _N, _P, _U, _SEMI = range(len(_KINDS))

#: The dialects the scanner reads: PostgreSQL's comments nest, SQLite's do not.
DIALECTS = ('postgresql', 'sqlite')

# ==== Limits =================================================================

#: The longest statement the door reads, in characters; a longer one is refused, naming this limit, before it is
#: scanned. Measured 2026-12-04, the longest statement any node sends is an insert lane's batch: SQLAlchemy's
#: insertmanyvalues puts at most 32,700 bound values in one INSERT (insertmanyvalues_max_parameters; SQLite's
#: dialect 999), each a placeholder of at most 8 characters with its separator (``$32700, ``), about 270,000
#: characters with the column list. DDL, the execute tool's and sql-ui's one statement per call, and the vector
#: and graph doors' own statements are far shorter. Bound values never count: they travel apart from the text.
MAX_STATEMENT_CHARS = 1_000_000

# ==== The rules' words =======================================================

#: Settings a node may not SET or RESET: the door's bounds, its lexing, and who it is.
BOUND_SETTINGS: FrozenSet[str] = frozenset(
    {
        'statement_timeout',
        'lock_timeout',
        'idle_in_transaction_session_timeout',
        'transaction_read_only',
        'default_transaction_read_only',
        'transaction_isolation',
        'session_authorization',
        'role',
        'standard_conforming_strings',
        'client_encoding',
    }
)

#: The session-level advisory-lock functions: a lock they take outlives the transaction.
SESSION_ADVISORY_LOCKS: FrozenSet[str] = frozenset(
    {'pg_advisory_lock', 'pg_advisory_lock_shared', 'pg_try_advisory_lock', 'pg_try_advisory_lock_shared'}
)

#: The SET and RESET forms that are no plain setting, refused by the word after SET [SESSION | LOCAL] or RESET.
_SET_FORMS = {
    'authorization': 'SESSION AUTHORIZATION changes who the session is',
    'session': 'SESSION AUTHORIZATION changes who the session is',
    'characteristics': "SESSION CHARACTERISTICS changes every transaction's defaults",
    'role': 'ROLE changes who the session is',
    'transaction': "TRANSACTION changes the transaction's mode",
    'names': 'NAMES changes client_encoding',
    'all': 'ALL resets every setting',
}

#: The first keywords of a statement that ends or opens a transaction (ROLLBACK and PREPARE are read further).
_TRANSACTION_WORDS: FrozenSet[str] = frozenset({'commit', 'end', 'abort', 'begin', 'start'})

# ==== How a statement's rows are read (review A5) ============================

#: Through ``DECLARE ... CURSOR FOR`` the statement: a query, or refused.
ROWS_CURSOR = 'cursor'
#: As ``WITH rr_returning AS (<it>) SELECT * FROM rr_returning LIMIT <cap + 1>``: DML ... RETURNING.
ROWS_RETURNING = 'returning'
#: As it is: no rows by its grammar, or one row of a utility.
ROWS_NONE = 'none'
#: A FETCH from a cursor the node declared: a count or ALL held to ``cap + 1`` rows (:func:`fetch_statement`).
ROWS_FETCH = 'fetch'

#: FETCH's directions that move one row whatever follows (ABSOLUTE and RELATIVE take a position, not a count).
_FETCH_ONE_ROW: FrozenSet[str] = frozenset({'next', 'prior', 'first', 'last', 'absolute', 'relative'})

#: The name of the door's own CTE around a statement whose rows ``DECLARE`` cannot take.
RETURNING_NAME = 'rr_returning'

#: The byte guard's two columns after a RETURNING wrapper's own (:func:`returning_statement`): the row's size as
#: text, and the running size of the rows up to it. The reader strips both before it shapes a row.
RETURNING_ROW_BYTES = 'rr_row_bytes'
RETURNING_TOTAL_BYTES = 'rr_total_bytes'

#: The first keywords of a data-modifying statement: rows only through a RETURNING clause.
_DML_WORDS: FrozenSet[str] = frozenset({'insert', 'update', 'delete', 'merge'})

#: Whether EXECUTE of a prepared statement is refused on every path. Under PgBouncer's transaction pooling a
#: prepared statement does not survive from one call to the next, and its rows could not be bounded before they are
#: read. Rod's decisions item 53 may reverse it: then False, and EXECUTE is sent as it is (ROWS_NONE).
EXECUTE_REFUSED = True

#: The first keywords of a statement that returns no rows by PostgreSQL's grammar (DDL, utilities), or one row of
#: a utility (SHOW, CALL) or a plan (EXPLAIN), and EXECUTE of a prepared statement when EXECUTE_REFUSED allows it
#: (its rows, then, are not bounded before they are read). Anything not here and not DML or FETCH goes through
#: DECLARE (fail closed).
_NO_ROWS_FIRST: FrozenSet[str] = frozenset(
    {
        'alter',
        'analyse',
        'analyze',
        'call',
        'checkpoint',
        'close',
        'cluster',
        'comment',
        'copy',
        'create',
        'deallocate',
        'declare',
        'discard',
        'do',
        'drop',
        'execute',
        'explain',
        'grant',
        'import',
        'listen',
        'load',
        'lock',
        'move',
        'notify',
        'prepare',
        'reassign',
        'refresh',
        'reindex',
        'release',
        'reset',
        'revoke',
        'rollback',
        'savepoint',
        'security',
        'set',
        'show',
        'truncate',
        'unlisten',
        'vacuum',
    }
)

# ==== Characters =============================================================

_SPACE = ' \t\n\r\f\v'
_HORIZONTAL_SPACE = ' \t\f\v'
_NEWLINE = '\n\r'
#: PostgreSQL's ``self`` and ``op_chars`` characters: punctuation and operators.
_PUNCT = ',()[].:+-*/%^<>=~!@#&|`?'
_DIGITS = '0123456789'
_HEX = '0123456789abcdefABCDEF'
#: ASCII upper case to lower case, and nothing else (PostgreSQL folds only ASCII in a keyword).
_ASCII_LOWER = {ord(c): ord(c) + 32 for c in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'}

#: PostgreSQL's ``ident_start`` as a character class: an ASCII letter, ``_``, or any non-ASCII character.
_IDENT_START = 'A-Za-z_\x80-\U0010ffff'

_SPACE_RUN = re.compile('[ \t\n\r\f\v]+')
_IDENT = re.compile(f'[{_IDENT_START}][{_IDENT_START}0-9$]*')
_PARAM = re.compile('\\$[0-9]+')
_DOLLAR_TAG = re.compile(f'\\$(?:[{_IDENT_START}][{_IDENT_START}0-9]*)?\\$')
#: PostgreSQL 16's numbers (scan.l ``decinteger``, ``hexinteger``, ``octinteger``, ``bininteger``, ``numeric``,
#: ``real``): an underscore only between two digits; ``1..2`` is ``1`` then ``..``.
_DEC = '[0-9](?:_?[0-9])*'
_NUMBER = re.compile(
    f'0[xX](?:_?[0-9A-Fa-f])+|0[oO](?:_?[0-7])+|0[bB](?:_?[01])+'
    f'|(?:{_DEC}(?:\\.(?!\\.)(?:{_DEC})?)?|\\.{_DEC})(?:[eE][-+]?{_DEC})?'
)
#: The newline that ends a ``--`` comment.
_NEWLINE_MARK = re.compile('[\n\r]')
#: The next quote or backslash of an E string.
_E_STOP = re.compile("['\\\\]")
#: The next opening or closing mark inside a nesting block comment.
_COMMENT_MARK = re.compile('/\\*|\\*/')
#: In a count-only scan, a run of characters that can open nothing (digits, whitespace, inert punctuation): read
#: as one token. Letters, quotes, ``$``, ``;``, ``-``, ``/`` and anything unknown are left to the full rules.
_INERT_RUN = re.compile('[0-9 \t\n\r\f\v,()\\[\\].:+*%^<>=~!@#&|`?]+')
_INERT_FIRST = frozenset('0123456789,()[].:+*%^<>=~!@#&|`?')
# SQLite's: [ and ` open a quoted name there, so they are no inert characters
_INERT_RUN_SQLITE = re.compile('[0-9 \t\n\r\f\v,().:+*%^<>=~!@#&|?]+')
_INERT_FIRST_SQLITE = frozenset('0123456789,().:+*%^<>=~!@#&|?')


def _ident_start(c: str) -> bool:
    """PostgreSQL's ``ident_start``: an ASCII letter, ``_``, or any non-ASCII character."""
    return ('a' <= c <= 'z') or ('A' <= c <= 'Z') or c == '_' or c >= '\x80'


def _ident_cont(c: str) -> bool:
    """PostgreSQL's ``ident_cont``: ``ident_start``, a digit, or ``$``."""
    return _ident_start(c) or c in _DIGITS or c == '$'


# ==== Errors =================================================================


class StatementError(ValueError):
    """A statement the door refuses: its words name the rule. A ``ValueError``, answered as a refusal."""

    code = 'INVALID_STATEMENT'


# ==== Tokens =================================================================


@dataclass(frozen=True)
class Token:
    """
    One token of a statement, as a rule reads it (:meth:`Statement.token`).

    Attributes:
        kind: :data:`WORD`, :data:`QUOTED`, :data:`STRING`, :data:`NUMBER`,
            :data:`PARAM`, :data:`PUNCT` or :data:`SEMICOLON`.
        text: A word lower-cased, a quoted identifier's name, a punctuation
            character, a number or placeholder as written; ``''`` for a string
            (its value is never kept).
        start: Where it starts in the statement's text.
        end: Where it ends (exclusive).
    """

    kind: str
    text: str
    start: int
    end: int


def _check_size(sql: Any) -> None:
    """
    Refuse a statement longer than :data:`MAX_STATEMENT_CHARS`, before anything reads it.

    Raises:
        StatementError: The text is longer, in words naming the limit.
    """
    if isinstance(sql, str) and len(sql) > MAX_STATEMENT_CHARS:
        raise StatementError(
            f'The SQL is {len(sql)} characters long; this door reads at most {MAX_STATEMENT_CHARS} '
            '(MAX_STATEMENT_CHARS) in one statement. Bind large values as $n parameters: they do not count.'
        )


def _check_text(sql: Any) -> None:
    """
    Refuse text the scanner cannot read at all: not a string, a NUL, or not valid Unicode.

    Raises:
        StatementError: The text names which.
    """
    if not isinstance(sql, str):
        raise StatementError('The SQL must be text.')
    if '\x00' in sql:
        raise StatementError('The SQL holds a NUL character, which no statement may hold.')
    try:
        sql.encode('utf-8')
    except UnicodeEncodeError:
        raise StatementError('The SQL is not valid UTF-8 text (it holds a lone surrogate).') from None


def _line_end(sql: str, i: int, nested: bool = True) -> int:
    """
    Where a ``--`` comment at ``i`` ends: its newline, or the end of the text.

    PostgreSQL (``nested``) ends it at LF or CR (``scan.l``'s newline); SQLite only at LF, so a bare CR stays
    inside the comment as SQLite reads it.
    """
    if not nested:
        newline = sql.find('\n', i)
        return newline if newline >= 0 else len(sql)
    newline = _NEWLINE_MARK.search(sql, i)
    return newline.start() if newline is not None else len(sql)


def _sqlite_quoted(sql: str, i: int) -> int:
    """
    Skip SQLite's ``[...]`` or backtick-quoted identifier at ``i``, read as one token as SQLite reads it.

    A ``[...]`` name ends at the first ``]`` (it cannot hold one); a backtick name ends at a backtick that is not
    doubled (two backticks are one in the name).

    Returns:
        Where the identifier ends (after its closing mark).

    Raises:
        StatementError: It is never closed.
    """
    if sql[i] == '[':
        close = sql.find(']', i + 1)
        if close < 0:
            raise StatementError('The SQL has a [ quoted name that is never closed.')
        return close + 1
    j = i + 1
    while True:
        close = sql.find('`', j)
        if close < 0:
            raise StatementError('The SQL has a ` quoted name that is never closed.')
        if sql.startswith('``', close):
            j = close + 2
            continue
        return close + 1


def _block_comment(sql: str, i: int, nested: bool) -> int:
    """
    Skip the block comment opening at ``i``.

    Args:
        sql: The text.
        i: The ``/*``.
        nested: Whether comments nest (PostgreSQL) or end at the first ``*/`` (SQLite).

    Returns:
        Where the comment ends (after its ``*/``).

    Raises:
        StatementError: It never closes.
    """
    if not nested:
        close = sql.find('*/', i + 2)
        if close < 0:
            raise StatementError('The SQL has a /* comment that is never closed.')
        return close + 2
    depth, j = 1, i + 2
    while True:
        mark = _COMMENT_MARK.search(sql, j)
        if mark is None:
            raise StatementError('The SQL has a /* comment that is never closed.')
        depth += 1 if mark.group() == '/*' else -1
        j = mark.end()
        if depth == 0:
            return j


def _skip_gap(sql: str, i: int, nested: bool) -> int:
    """Skip whitespace and comments from ``i``: where the next token starts (or the end of the text)."""
    n = len(sql)
    while i < n:
        if sql[i] in _SPACE:
            i = _SPACE_RUN.match(sql, i).end()
        elif sql.startswith('--', i):
            i = _line_end(sql, i, nested)
        elif sql.startswith('/*', i):
            i = _block_comment(sql, i, nested)
        else:
            break
    return i


def _continuation(sql: str, i: int) -> int:
    """
    Whether the string that closed just before ``i`` continues (scan.l's ``xqs`` state).

    It continues when only whitespace holding at least one newline, and
    ``--`` comments, stand between its close and another ``'``.

    Returns:
        The index of the continuing ``'``, or -1 when the string has ended.
    """
    n, j, newline = len(sql), i, False
    while j < n:
        c = sql[j]
        if c in _HORIZONTAL_SPACE:
            j += 1
        elif c in _NEWLINE:
            newline, j = True, j + 1
        elif sql.startswith('--', j):
            j = _line_end(sql, j)
        else:
            break
    return j if newline and j < n and sql[j] == "'" else -1


def _escape(sql: str, j: int) -> int:
    """
    Skip one escape of an E string, at its backslash ``j``: the backslash and the character after it.

    Every escape takes exactly one character after the backslash for where the
    string ends (octal, ``\\x`` and Unicode digits are no quotes); a ``\\u``
    or ``\\U`` short of its hex digits is refused, as PostgreSQL refuses it.

    Returns:
        Where the escape's next character starts.

    Raises:
        StatementError: A short Unicode escape, or the text ends in the escape.
    """
    n = len(sql)
    if j + 1 >= n:
        raise StatementError("The SQL has an E'' string that is never closed.")
    width = {'u': 4, 'U': 8}.get(sql[j + 1])
    if width is not None:
        if j + 2 + width <= n and all(sql[k] in _HEX for k in range(j + 2, j + 2 + width)):
            return j + 2 + width
        raise StatementError(
            "The SQL has an E'' string with a \\u or \\U escape short of its hex digits (four or eight), which "
            'PostgreSQL refuses as an invalid Unicode escape.'
        )
    return j + 2


def _string(sql: str, i: int, escapes: bool) -> int:
    """
    Skip the string whose opening quote is at ``i``, its continuations included.

    Args:
        sql: The text.
        i: The opening ``'``.
        escapes: Whether a backslash starts an escape (an E string).

    Returns:
        Where the string ends (after its last closing quote).

    Raises:
        StatementError: It never closes, or an escape is one PostgreSQL refuses.
    """
    n, j = len(sql), i + 1
    while True:
        # Step 1: the next quote (an E string's next quote or backslash)
        if escapes:
            stop = _E_STOP.search(sql, j)
            if stop is None:
                break
            k = stop.start()
            if sql[k] == '\\':
                j = _escape(sql, k)
                continue
        else:
            k = sql.find("'", j)
            if k < 0:
                break
        # Step 2: a doubled quote is one quote; otherwise the string closes, unless a newline continues it
        if k + 1 < n and sql[k + 1] == "'":
            j = k + 2
            continue
        follow = _continuation(sql, k + 1)
        if follow < 0:
            return k + 1
        j = follow + 1
    raise StatementError('The SQL has a quoted string that is never closed.')


def _quoted_body(sql: str, i: int) -> Tuple[int, str]:
    """
    Read the double-quoted body opening at ``i``.

    Returns:
        Where it ends, and its text (``""`` made one quote).

    Raises:
        StatementError: It never closes, or it is empty (PostgreSQL: zero-length delimited identifier).
    """
    n, j = len(sql), i + 1
    while True:
        k = sql.find('"', j)
        if k < 0:
            raise StatementError('The SQL has a quoted identifier that is never closed.')
        if k + 1 < n and sql[k + 1] == '"':
            j = k + 2
            continue
        name = sql[i + 1 : k].replace('""', '"')
        if not name:
            raise StatementError('The SQL has an empty quoted identifier (""), which PostgreSQL refuses.')
        return k + 1, name


def _uescape(sql: str, j: int, nested: bool) -> Tuple[int, str]:
    """
    Read the optional ``UESCAPE 'c'`` after a ``U&"..."`` identifier that ended at ``j``.

    Returns:
        Where the identifier's token ends (after the clause, when there is one) and its escape character.

    Raises:
        StatementError: UESCAPE not followed by a one-character simple string, or an escape PostgreSQL refuses.
    """
    k = _skip_gap(sql, j, nested)
    word = _IDENT.match(sql, k)
    if word is None or sql[k : word.end()].translate(_ASCII_LOWER) != 'uescape':
        return j, '\\'
    k = _skip_gap(sql, word.end(), nested)
    if not (k + 2 < len(sql) and sql[k] == "'" and sql[k + 2] == "'" and sql[k + 1] != "'"):
        raise StatementError(
            "The SQL has a UESCAPE not followed by a one-character string ('c'), which PostgreSQL refuses."
        )
    escape = sql[k + 1]
    if escape in _HEX or escape in '+"' or escape in _SPACE:
        raise StatementError('The SQL has a UESCAPE character PostgreSQL refuses (a hex digit, +, a quote or a space).')
    return k + 3, escape


def _unicode_name(body: str, escape: str) -> str:
    """
    Decode a ``U&"..."`` identifier's body: ``<esc>XXXX``, ``<esc>+XXXXXX`` and a doubled escape, as PostgreSQL does.

    Raises:
        StatementError: An escape PostgreSQL refuses (short, out of range, a lone surrogate, NUL).
    """
    out: List[str] = []
    i, n, high = 0, len(body), 0
    bad = 'The SQL has a U&"..." identifier with an invalid Unicode escape, which PostgreSQL refuses.'
    while i < n:
        c = body[i]
        if c != escape:
            if high:
                raise StatementError(bad)
            out.append(c)
            i += 1
            continue
        if i + 1 < n and body[i + 1] == escape:
            if high:
                raise StatementError(bad)
            out.append(escape)
            i += 2
            continue
        start, width = (i + 2, 6) if i + 1 < n and body[i + 1] == '+' else (i + 1, 4)
        digits = body[start : start + width]
        if len(digits) != width or any(d not in _HEX for d in digits):
            raise StatementError(bad)
        point, i = int(digits, 16), start + width
        if 0xD800 <= point <= 0xDBFF:
            if high:
                raise StatementError(bad)
            high = point
            continue
        if 0xDC00 <= point <= 0xDFFF:
            if not high:
                raise StatementError(bad)
            point, high = 0x10000 + ((high - 0xD800) << 10) + (point - 0xDC00), 0
        elif high:
            raise StatementError(bad)
        if point == 0 or point > 0x10FFFF:
            raise StatementError(bad)
        out.append(chr(point))
    if high:
        raise StatementError(bad)
    return ''.join(out)


def _read_quoted(sql: str, i: int, nested: bool) -> Tuple[int, str]:
    """
    Read the quoted identifier at ``i``: ``"..."``, or ``U&"..."`` with its optional UESCAPE clause.

    Returns:
        Where its token ends, and its name.

    Raises:
        StatementError: An identifier PostgreSQL refuses.
    """
    if sql[i] == '"':
        return _quoted_body(sql, i)
    end, body = _quoted_body(sql, i + 2)
    end, escape = _uescape(sql, end, nested)
    name = _unicode_name(body, escape)
    if not name:
        raise StatementError('The SQL has an empty quoted identifier, which PostgreSQL refuses.')
    return end, name


def _dollar(sql: str, i: int) -> int:
    """
    Skip the dollar-quoted string opening at ``i``.

    Returns:
        Where it ends (after its closing tag).

    Raises:
        StatementError: The ``$`` opens no dollar quote (and is no placeholder), or the quote never closes.
    """
    tag = _DOLLAR_TAG.match(sql, i)
    if tag is None:
        raise StatementError('The SQL has a $ that opens neither a $n placeholder nor a dollar quote.')
    close = sql.find(tag.group(), tag.end())
    if close < 0:
        raise StatementError('The SQL has a dollar-quoted string that is never closed.')
    return close + len(tag.group())


def _lex(sql: str, nested: bool, *, fast: bool = False) -> Iterator[Tuple[int, int, int]]:
    """
    The tokens of the text, ``;`` among them, by PostgreSQL's lexical rules: ``(kind code, start, end)``.

    Args:
        sql: The text, already checked by :func:`_check_text`.
        nested: Whether block comments nest.
        fast: A count-only scan: a run of characters that can open nothing
            (digits, whitespace, inert punctuation) is one token. Where the
            strings, comments and ``;`` are is read exactly as in a full scan.

    Yields:
        Each token in order; comments and whitespace yield none.

    Raises:
        StatementError: Anything the scanner does not fully understand.
    """
    n, i = len(sql), 0
    # SQLite (nested False) reads [ and ` as quoted names, so a count-only scan may not run over them
    inert_first, inert_run = (_INERT_FIRST, _INERT_RUN) if nested else (_INERT_FIRST_SQLITE, _INERT_RUN_SQLITE)
    while i < n:
        c = sql[i]
        # Step 1: whitespace and comments (a -- comment ends at LF or CR in PostgreSQL, at LF only in SQLite)
        if c in _SPACE:
            i = _SPACE_RUN.match(sql, i).end()
        elif c == '-' and sql.startswith('--', i):
            i = _line_end(sql, i, nested)
        elif c == '/' and sql.startswith('/*', i):
            i = _block_comment(sql, i, nested)
        # Step 2: strings, quoted identifiers, placeholders and dollar quotes
        elif c == "'":
            end = _string(sql, i, escapes=False)
            yield _S, i, end
            i = end
        elif c == '"':
            end, _ = _read_quoted(sql, i, nested)
            yield _Q, i, end
            i = end
        elif not nested and c in '[`':
            # SQLite's [name] and `name`: one quoted name, whatever it holds (a ; included)
            end = _sqlite_quoted(sql, i)
            yield _Q, i, end
            i = end
        elif c == '$':
            param = _PARAM.match(sql, i)
            if param is not None:
                end = param.end()
                if end < n and _ident_cont(sql[end]):
                    raise StatementError('The SQL has letters, _ or $ directly after a $n placeholder.')
                yield _P, i, end
            else:
                end = _dollar(sql, i)
                yield _S, i, end
            i = end
        # Step 3: the end of a statement
        elif c == ';':
            yield _SEMI, i, i + 1
            i += 1
        # Step 4: a count-only scan reads what opens nothing as one run
        elif fast and c in inert_first:
            end = inert_run.match(sql, i).end()
            yield _U, i, end
            i = end
        # Step 5: numbers; whatever follows one is read from its own start
        elif c in _DIGITS or (c == '.' and i + 1 < n and sql[i + 1] in _DIGITS):
            end = _NUMBER.match(sql, i).end()
            yield _N, i, end
            i = end
        # Step 6: identifiers and keywords, and the strings a one-letter prefix opens (E'', B'', X'', N'', U&'')
        elif _ident_start(c):
            k = _IDENT.match(sql, i).end()
            word = sql[i:k]
            if k < n and sql[k] == "'" and word in ('e', 'E', 'b', 'B', 'x', 'X', 'n', 'N'):
                end = _string(sql, k, escapes=word in ('e', 'E'))
                yield _S, i, end
            elif word in ('u', 'U') and sql.startswith("&'", k):
                end = _string(sql, k + 1, escapes=False)
                yield _S, i, end
            elif word in ('u', 'U') and sql.startswith('&"', k):
                end, _ = _read_quoted(sql, i, nested)
                yield _Q, i, end
            else:
                end = k
                yield _W, i, end
            i = end
        # Step 7: punctuation and operators, one character each (a comment start inside an operator is seen at
        # its own position, as PostgreSQL cuts the operator there)
        elif c in _PUNCT:
            yield _U, i, i + 1
            i += 1
        else:
            raise StatementError(f'The SQL has a character this door does not read (U+{ord(c):04X}).')


def _nested(dialect: str) -> bool:
    """Whether the dialect's block comments nest; refuses a dialect the scanner does not read."""
    if dialect not in DIALECTS:
        raise StatementError(f'The statement scanner does not read the {dialect} dialect.')
    return dialect == 'postgresql'


def _survey(sql: str, nested: bool) -> Tuple[int, str]:
    """
    Count the text's non-empty statements by a count-only scan, and read the first one's first keyword.

    Returns:
        The count, and the first statement's first keyword (``''`` when it starts with no word).
    """
    count, open_, first = 0, False, None
    for kind, start, end in _lex(sql, nested, fast=True):
        if kind == _SEMI:
            if open_:
                count, open_ = count + 1, False
            continue
        if first is None:
            first = sql[start:end].translate(_ASCII_LOWER) if kind == _W else ''
        open_ = True
    return count + (1 if open_ else 0), first or ''


# ==== Statements =============================================================


class Statement:
    """
    The one statement of a call: its text and its tokens, stored compactly.

    Attributes:
        text: The statement from its first token to its last: no leading or
            trailing comment, no ``;``.
        dialect: The dialect it was read in.
    """

    __slots__ = ('text', 'dialect', '_kinds', '_starts', '_ends')

    def __init__(self, text: str, dialect: str, kinds: bytes, starts: array, ends: array) -> None:
        """
        Hold one statement's text and tokens (built by :func:`parse_statement`).

        Args:
            text: The statement's text.
            dialect: Its dialect.
            kinds: Each token's kind code.
            starts: Each token's start in ``text``.
            ends: Each token's end in ``text``.
        """
        self.text = text
        self.dialect = dialect
        self._kinds = kinds
        self._starts = starts
        self._ends = ends

    def __repr__(self) -> str:
        """The statement's length and token count, never its text."""
        return f'Statement({len(self.text)} characters, {len(self)} tokens)'

    def __len__(self) -> int:
        """How many tokens the statement holds."""
        return len(self._kinds)

    def kind(self, index: int) -> str:
        """The kind of the token at ``index`` (:data:`WORD` ...); ``''`` past the end."""
        return _KINDS[self._kinds[index]] if 0 <= index < len(self._kinds) else ''

    def word(self, index: int) -> str:
        """The token at ``index`` lower-cased when it is a word; ``''`` otherwise."""
        if 0 <= index < len(self._kinds) and self._kinds[index] == _W:
            return self.text[self._starts[index] : self._ends[index]].translate(_ASCII_LOWER)
        return ''

    def punct(self, index: int) -> str:
        """The punctuation character at ``index``; ``''`` when the token there is not one."""
        if 0 <= index < len(self._kinds) and self._kinds[index] == _U:
            return self.text[self._starts[index] : self._ends[index]]
        return ''

    def name(self, index: int) -> str:
        """A word (lower-cased) or a quoted identifier's name at ``index``; ``''`` for any other token."""
        if not 0 <= index < len(self._kinds):
            return ''
        if self._kinds[index] == _W:
            return self.word(index)
        if self._kinds[index] == _Q:
            return _read_quoted(self.text, self._starts[index], self.dialect == 'postgresql')[1]
        return ''

    def span(self, index: int) -> Tuple[int, int]:
        """Where the token at ``index`` starts and ends in :attr:`text`."""
        return self._starts[index], self._ends[index]

    def token(self, index: int) -> Token:
        """The token at ``index``, its text read as :class:`Token` names it."""
        kind = self._kinds[index]
        start, end = self._starts[index], self._ends[index]
        if kind == _W or kind == _Q:
            text = self.name(index)
        elif kind == _S:
            text = ''
        else:
            text = self.text[start:end]
        return Token(_KINDS[kind], text, start, end)

    @property
    def tokens(self) -> Tuple[Token, ...]:
        """Every token, built on demand (a rule reads them by index instead)."""
        return tuple(self.token(index) for index in range(len(self)))

    def words(self, count: int) -> Tuple[str, ...]:
        """
        The statement's first ``count`` keywords, lower-cased; fewer when a token that is no word comes first.

        Args:
            count: How many.

        Returns:
            The words.
        """
        words: List[str] = []
        for index in range(min(count, len(self))):
            if self._kinds[index] != _W:
                break
            words.append(self.word(index))
        return tuple(words)

    @property
    def first_keyword(self) -> str:
        """The first keyword, lower-cased; ``''`` when the statement starts with something else."""
        return self.word(0)


def _parse(sql: str, dialect: str) -> Statement:
    """
    The text's one statement, with no length limit (the door's own wrapping of a statement already read).

    Raises:
        StatementError: No statement, more than one, or text the scanner does not fully understand.
    """
    _check_text(sql)
    kinds, starts, ends = bytearray(), array('q'), array('q')
    ranges: List[Tuple[int, int]] = []
    low = 0
    for kind, start, end in _lex(sql, _nested(dialect)):
        if kind == _SEMI:
            if len(kinds) > low:
                ranges.append((low, len(kinds)))
            low = len(kinds)
            continue
        kinds.append(kind)
        starts.append(start)
        ends.append(end)
    if len(kinds) > low:
        ranges.append((low, len(kinds)))
    if not ranges:
        raise StatementError('The SQL holds no statement.')
    if len(ranges) > 1:
        raise StatementError(
            f'The SQL holds {len(ranges)} statements; this door takes exactly one per call (a trailing ; '
            'and comments are fine).'
        )
    base = starts[0]
    return Statement(
        text=sql[base : ends[-1]],
        dialect=dialect,
        kinds=bytes(kinds),
        starts=array('q', (start - base for start in starts)),
        ends=array('q', (end - base for end in ends)),
    )


def statement_count(sql: str, dialect: str = 'postgresql') -> int:
    """
    How many non-empty statements the text holds, by the dialect's lexical rules.

    Args:
        sql: The text, at most :data:`MAX_STATEMENT_CHARS` characters.
        dialect: ``postgresql`` (comments nest) or ``sqlite``.

    Returns:
        The count; 0 for text of only whitespace, comments and ``;``.

    Raises:
        StatementError: Text the scanner does not fully understand, or too long.
    """
    _check_size(sql)
    _check_text(sql)
    return _survey(sql, _nested(dialect))[0]


def parse_statement(sql: str, dialect: str = 'postgresql') -> Statement:
    """
    The text's one statement.

    Args:
        sql: The text, at most :data:`MAX_STATEMENT_CHARS` characters.
        dialect: ``postgresql`` or ``sqlite``.

    Returns:
        The statement.

    Raises:
        StatementError: Too long, no statement, more than one, or text the scanner does not fully understand.
    """
    _check_size(sql)
    return _parse(sql, dialect)


def one_statement(sql: str, dialect: str = 'postgresql') -> str:
    """
    The text's one statement, as it will be sent.

    Args:
        sql: The text.
        dialect: ``postgresql`` or ``sqlite``.

    Returns:
        The statement from its first token to its last.

    Raises:
        StatementError: Too long, no statement, more than one, or text the scanner does not fully understand.
    """
    return parse_statement(sql, dialect).text


def first_keyword(sql: str) -> str:
    """
    The text's first keyword, lower-cased, by PostgreSQL's rules; ``''`` when it has none or cannot be read.

    Never raises: a cache rule's helper (which DDL drops the schema cache), not a check.
    """
    try:
        _check_text(sql)
        for kind, start, end in _lex(sql, nested=True):
            return sql[start:end].translate(_ASCII_LOWER) if kind == _W else ''
    except StatementError:
        pass
    return ''


# ==== The text the driver gets ===============================================


def driver_sql(statement: Statement, params: Optional[Sequence[Any]], dialect: str) -> Tuple[str, Any]:
    """
    The text and the values the driver gets for a statement: its ``$n`` placeholders bound from its own tokens.

    Only the scanner's PARAM tokens are placeholders: a ``$1`` (or a ``:name``,
    a ``%s``, a ``?``) inside a string, a dollar quote, a quoted identifier or
    a comment is text, sent as written.

    - ``postgresql`` (psycopg2, which interpolates on the client): each
      placeholder becomes ``%(pN)s`` and every other ``%`` becomes ``%%``;
      the values are a dict ``{'pN': value}``.
    - ``sqlite`` (sqlite3, which binds on the server): each placeholder becomes
      ``?``; the values are a tuple in the placeholders' order (``$1`` twice is
      its value twice).
    - No placeholder at all: the statement's text as it is, and None: the
      caller sends it with no parameters, so psycopg2 leaves every ``%`` alone.

    Args:
        statement: The statement (:func:`parse_statement`).
        params: The values of ``$1..$n``, or None.
        dialect: ``postgresql`` or ``sqlite``.

    Returns:
        ``(text, values)``: values a dict (PostgreSQL), a tuple (SQLite), or None.

    Raises:
        StatementError: A placeholder ``$0`` or past the values given.
    """
    _nested(dialect)
    values = list(params or [])
    text = statement.text
    pieces: List[str] = []
    named: Dict[str, Any] = {}
    ordered: List[Any] = []
    last = 0
    for index in range(len(statement)):
        if statement._kinds[index] != _P:
            continue
        start, end = statement.span(index)
        number = int(text[start + 1 : end])
        if number < 1 or number > len(values):
            raise StatementError(
                f'The SQL has the placeholder ${number}, and {len(values)} value(s) were given for $1..$n.'
            )
        if dialect == 'postgresql':
            pieces.append(text[last:start].replace('%', '%%'))
            pieces.append(f'%(p{number})s')
            named[f'p{number}'] = values[number - 1]
        else:
            pieces.append(text[last:start])
            pieces.append('?')
            ordered.append(values[number - 1])
        last = end
    if last == 0:
        return text, None
    if dialect == 'postgresql':
        pieces.append(text[last:].replace('%', '%%'))
        return ''.join(pieces), named
    pieces.append(text[last:])
    return ''.join(pieces), tuple(ordered)


def one_wire_statement(text: str, dialect: str, first_keyword: str) -> None:
    """
    Check the text exactly as it goes on the wire: one statement, with the first keyword the door read.

    The backstop under :func:`driver_sql`: PostgreSQL's text is psycopg2's
    ``mogrify`` of it (the values in place, quoted by the driver); SQLite's is
    the text sent, its values bound apart. Whatever the driver did to the
    text, a second statement or another statement than the one judged is
    refused before anything is sent. The text is not held to
    :data:`MAX_STATEMENT_CHARS` (bound values make it longer) and is read by a
    count-only scan, its memory flat whatever its length.

    Args:
        text: The text the driver sends.
        dialect: ``postgresql`` or ``sqlite``.
        first_keyword: The first keyword of the statement as the door read it (``''`` for none).

    Raises:
        StatementError: Not exactly one statement, another first keyword, or text the scanner cannot read.
    """
    _check_text(text)
    count, keyword = _survey(text, _nested(dialect))
    if count != 1 or keyword != first_keyword:
        raise StatementError(
            f'The SQL as the driver would send it, its values in place, reads as {count} statement(s) starting '
            f'with "{keyword}", not the one "{first_keyword}" statement this door read: nothing was sent.'
        )


# ==== How a statement's rows are read (review A5) ============================


def _close_paren(statement: Statement, index: int) -> Optional[int]:
    """The index of the ``)`` matching the ``(`` at ``index``; None when it never closes."""
    depth = 0
    for position in range(index, len(statement)):
        mark = statement.punct(position)
        if mark == '(':
            depth += 1
        elif mark == ')':
            depth -= 1
            if depth == 0:
                return position
    return None


def _with_main(statement: Statement) -> Optional[int]:
    """
    Where the main statement of a ``WITH`` starts, past its list of CTEs; None when the list is not read cleanly.

    Read strictly: ``WITH [RECURSIVE] name [(columns)] AS [[NOT] MATERIALIZED]
    (body) [, ...]``. A SEARCH or CYCLE clause, or anything else, is not read
    (None), and the caller fails closed.
    """
    index, count = 1, len(statement)
    if statement.word(index) == 'recursive':
        index += 1
    while True:
        # Step 1: the CTE's name and its optional column list
        if statement.kind(index) not in (WORD, QUOTED):
            return None
        index += 1
        if statement.punct(index) == '(':
            close = _close_paren(statement, index)
            if close is None:
                return None
            index = close + 1
        # Step 2: AS [[NOT] MATERIALIZED] (body)
        if statement.word(index) != 'as':
            return None
        index += 1
        if statement.word(index) == 'not':
            index += 1
            if statement.word(index) != 'materialized':
                return None
            index += 1
        elif statement.word(index) == 'materialized':
            index += 1
        if statement.punct(index) != '(':
            return None
        close = _close_paren(statement, index)
        if close is None:
            return None
        index = close + 1
        # Step 3: another CTE, or the main statement
        if statement.punct(index) == ',':
            index += 1
            continue
        return index if index < count and statement.word(index) not in ('search', 'cycle') else None


def _top_level(statement: Statement, start: int) -> Iterator[int]:
    """The indexes of the tokens from ``start`` that sit at its parenthesis depth (outside every nested ``(...)``)."""
    depth = 0
    for index in range(start, len(statement)):
        mark = statement.punct(index)
        if mark == '(':
            depth += 1
        elif mark == ')':
            depth -= 1
        elif depth == 0:
            yield index


def _select_into(statement: Statement, main: int) -> bool:
    """
    Whether a SELECT is ``SELECT ... INTO`` a new table (no rows): a top-level ``INTO`` that is no column label.

    ``INTO`` is reserved and may name a column only after ``AS`` or a ``.``
    (PostgreSQL's AS_LABEL keywords); anywhere else at the top level it is
    the SELECT's INTO clause.
    """
    for index in _top_level(statement, main):
        if statement.word(index) == 'into' and statement.word(index - 1) != 'as' and statement.punct(index - 1) != '.':
            return True
    return False


def row_route(statement: Statement) -> str:
    """
    How the door reads what a PostgreSQL statement sent to ``execute`` returns (review A5).

    Args:
        statement: The statement.

    Returns:
        :data:`ROWS_CURSOR`, :data:`ROWS_RETURNING`, :data:`ROWS_FETCH` or :data:`ROWS_NONE` (see the module docstring).
    """
    main, modifying_head = 0, False
    # Step 1: a WITH's main statement, past its CTEs; a list not read cleanly goes through DECLARE (fail closed)
    if statement.word(0) == 'with':
        found = _with_main(statement)
        if found is None:
            return ROWS_CURSOR
        main = found
        modifying_head = any(statement.word(index) in _DML_WORDS for index in range(main))
    first = statement.word(main)
    # Step 2: DML has rows only through its RETURNING clause (RETURNING is reserved: only the clause is that word)
    if first in _DML_WORDS:
        returning = any(statement.word(index) == 'returning' for index in _top_level(statement, main))
        return ROWS_RETURNING if returning else ROWS_NONE
    # Step 3: DDL and the utilities that return no rows, or one; a FETCH from the node's own cursor, held to the cap
    if main == 0 and first in _NO_ROWS_FIRST:
        return ROWS_NONE
    if main == 0 and first == 'fetch':
        return ROWS_FETCH
    # Step 4: SELECT ... INTO creates a table and returns nothing
    if first == 'select' and _select_into(statement, main):
        return ROWS_NONE
    # Step 5: a query beside a data-modifying WITH: DECLARE refuses it, so it is wrapped too; else DECLARE
    return ROWS_RETURNING if modifying_head else ROWS_CURSOR


def returning_statement(statement: Statement, limit: int, *, max_bytes: Optional[int] = None) -> Statement:
    """
    A :data:`ROWS_RETURNING` statement wrapped so libpq holds at most ``limit`` of its rows.

    ``WITH rr_returning AS (<statement>) SELECT * FROM rr_returning LIMIT
    <limit>``; a statement with a WITH list of its own keeps it in front, and
    its main statement becomes the last CTE (a data-modifying statement in
    WITH must sit at the top level). Its placeholders are kept for
    :func:`driver_sql`.

    With ``max_bytes`` the rows are also bounded in bytes on the server
    (review A5), the way the graph door guards a ``$params`` plan: each row
    carries its own size and the running size up to it, as text
    (:data:`RETURNING_ROW_BYTES`, :data:`RETURNING_TOTAL_BYTES`, the last
    two columns), and a row is sent only while the rows BEFORE it stay
    within ``max_bytes``::

        WITH rr_returning AS (<statement>)
        SELECT * FROM (SELECT rr_returning.*,
                              octet_length(rr_returning::text) AS rr_row_bytes,
                              sum(octet_length(rr_returning::text)) OVER (ROWS BETWEEN UNBOUNDED PRECEDING
                                                                          AND CURRENT ROW) AS rr_total_bytes
                         FROM rr_returning) rr_guarded
         WHERE rr_total_bytes - rr_row_bytes <= <max_bytes> LIMIT <limit>

    So nothing past the row whose running size passes the cap is sent, and
    the reader refuses that row (its running size is over) as it reads it.
    The crossing row itself is sent whole: one row is the remaining bound.
    The data-modifying statement still runs to its end on the server.

    Args:
        statement: The statement, :data:`ROWS_RETURNING` by :func:`row_route`.
        limit: The most rows to read: the cap plus one, so an overflow is seen.
        max_bytes: The byte cap of the result, or None for rows only.

    Returns:
        The wrapped statement.
    """
    text = statement.text
    main = _with_main(statement) if statement.word(0) == 'with' else None
    if max_bytes is None:
        tail = f' SELECT * FROM {RETURNING_NAME} LIMIT {int(limit)}'
    else:
        size = f'pg_catalog.octet_length({RETURNING_NAME}::pg_catalog.text)'
        running = f'pg_catalog.sum({size}) OVER (ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)'
        tail = (
            f' SELECT * FROM (SELECT {RETURNING_NAME}.*, {size} AS {RETURNING_ROW_BYTES}, {running} AS '
            f'{RETURNING_TOTAL_BYTES} FROM {RETURNING_NAME}) rr_guarded WHERE {RETURNING_TOTAL_BYTES} - '
            f'{RETURNING_ROW_BYTES} <= {int(max_bytes)} LIMIT {int(limit)}'
        )
    if main:
        head, body = text[: statement.span(main - 1)[1]], text[statement.span(main)[0] :]
        wrapped = f'{head}, {RETURNING_NAME} AS ({body}){tail}'
    else:
        wrapped = f'WITH {RETURNING_NAME} AS ({text}){tail}'
    return _parse(wrapped, statement.dialect)


def _fetch_count(statement: Statement, index: int) -> int:
    """
    The FETCH count at ``index``: a plain integer as PostgreSQL reads one (decimal, 0x, 0o, 0b, underscores).

    Raises:
        StatementError: Any other number (a fraction, an exponent): the door cannot hold it to the cap.
    """
    start, end = statement.span(index)
    digits = statement.text[start:end].replace('_', '')
    try:
        return int(digits, 10) if digits.isdigit() else int(digits, 0)
    except ValueError:
        raise StatementError(
            'A FETCH count must be a whole number (or ALL): the door reads at most the result cap of a cursor, and '
            'this count is no whole number it can read.'
        ) from None


def fetch_statement(statement: Statement, limit: int) -> Statement:
    """
    A :data:`ROWS_FETCH` statement held to ``limit`` rows (review A5): a FETCH from a cursor the node declared.

    - NEXT, PRIOR, FIRST, LAST, ABSOLUTE n, RELATIVE n, a bare FORWARD or
      BACKWARD, and no direction move one row each: the statement as it is.
    - A count (``n``, ``-n``, ``FORWARD n``, ``BACKWARD n``) and ALL (``ALL``,
      ``FORWARD ALL``, ``BACKWARD ALL``) become ``FETCH FORWARD|BACKWARD
      <min(|n|, limit)>`` and the original text from the token after the count
      (FROM or IN and the cursor's name, verbatim); a sign sets the
      direction. ``limit`` is the cap plus one, so a result over the cap is
      still seen to overflow, while libpq holds no more than ``limit`` rows.

    Args:
        statement: The statement, :data:`ROWS_FETCH` by :func:`row_route`.
        limit: The most rows to fetch.

    Returns:
        The statement to send.

    Raises:
        StatementError: A count that is no whole number.
    """
    # Step 1: the direction; one that moves one row is sent as it is
    index, forward = 1, True
    direction = statement.word(index)
    if direction in _FETCH_ONE_ROW:
        return statement
    if direction in ('forward', 'backward'):
        forward, index = direction == 'forward', index + 1
    # Step 2: a signed count, or ALL; neither is one row (a bare FORWARD or BACKWARD, or none at all)
    sign = statement.punct(index)
    if sign in ('+', '-') and statement.kind(index + 1) == NUMBER:
        index += 1
        forward = forward if sign == '+' else not forward
    if statement.kind(index) == NUMBER:
        rows = abs(_fetch_count(statement, index))
    elif statement.word(index) == 'all':
        rows = limit
    else:
        return statement
    # Step 3: the count held to the limit, then the rest as written
    rest = statement.text[statement.span(index + 1)[0] :] if index + 1 < len(statement) else ''
    text = f'FETCH {"FORWARD" if forward else "BACKWARD"} {min(rows, int(limit))}'
    return _parse(f'{text} {rest}' if rest else text, statement.dialect)


# ==== The rules ==============================================================


def _savepoint_form(statement: Statement) -> bool:
    """Whether the statement is SAVEPOINT, RELEASE or ROLLBACK [WORK | TRANSACTION] TO."""
    words = statement.words(3)
    if not words:
        return False
    if words[0] in ('savepoint', 'release'):
        return True
    if words[0] == 'rollback':
        rest = words[1:]
        if rest and rest[0] in ('work', 'transaction'):
            rest = rest[1:]
        return bool(rest) and rest[0] == 'to'
    return False


#: The bare transaction-control statements execute takes as the door's own begin, commit and rollback, by their
#: words: what the node's SQL did on its own connection (rocketride_sql's execute tool, a person typing BEGIN), kept
#: as R10 keeps a savepoint statement by mapping it onto its own. Any other form (an isolation level, READ ONLY,
#: AND CHAIN, BEGIN IMMEDIATE, PREPARE TRANSACTION) is no bare one and stays refused.
_TRANSACTION_VERBS: Dict[Tuple[str, ...], str] = {
    ('begin',): 'begin',
    ('begin', 'work'): 'begin',
    ('begin', 'transaction'): 'begin',
    ('start', 'transaction'): 'begin',
    ('commit',): 'commit',
    ('commit', 'work'): 'commit',
    ('commit', 'transaction'): 'commit',
    ('end',): 'commit',
    ('end', 'work'): 'commit',
    ('end', 'transaction'): 'commit',
    ('rollback',): 'rollback',
    ('rollback', 'work'): 'rollback',
    ('rollback', 'transaction'): 'rollback',
    ('abort',): 'rollback',
    ('abort', 'work'): 'rollback',
    ('abort', 'transaction'): 'rollback',
}


def transaction_verb(statement: Statement) -> Optional[str]:
    """
    The door operation a bare transaction-control statement stands for: ``begin``, ``commit`` or ``rollback``.

    Args:
        statement: The call's one statement.

    Returns:
        The operation, or None when the statement is no bare BEGIN, START
        TRANSACTION, COMMIT, END, ROLLBACK or ABORT (with an optional WORK or
        TRANSACTION): a form with any option stays refused.
    """
    if len(statement) > 2 or any(kind != _W for kind in statement._kinds):
        return None
    return _TRANSACTION_VERBS.get(statement.words(2))


def _ends_transaction(statement: Statement) -> bool:
    """Whether the statement ends or opens a transaction (COMMIT, ROLLBACK, END, ABORT, BEGIN, START, PREPARE TRANSACTION)."""
    words = statement.words(2)
    if not words:
        return False
    if words[0] in _TRANSACTION_WORDS:
        return True
    if words[0] == 'rollback':
        return not _savepoint_form(statement)
    return words[0] == 'prepare' and words[1:2] == ('transaction',)


def _changes_bounds(statement: Statement) -> Optional[str]:
    """
    Whether the statement changes the door's bounds; the rule's words when it does.

    Returns:
        The refusal's words, or None.
    """
    first = statement.first_keyword
    # Step 1: DISCARD, in any form, resets the session under the door
    if first == 'discard':
        return 'DISCARD resets the session the door runs on.'
    if first not in ('set', 'reset'):
        return None
    # Step 2: the name after SET [SESSION | LOCAL], or after RESET
    index = 1
    if first == 'set' and statement.word(1) in ('session', 'local'):
        index = 2
    # A word folds to lower case; a quoted name is compared lower-cased, as GUC names are
    name = statement.name(index).translate(_ASCII_LOWER)
    if not name:
        return f'{first.upper()} names no setting this door can read.'
    # Step 3: a dotted name is a custom setting (myapp.x, even statement_timeout.x): never one of the door's bounds
    if statement.punct(index + 1) == '.':
        return None
    # Step 4: the forms that change who the session is, or every transaction's mode
    if statement.kind(index) == WORD and name in _SET_FORMS:
        return f'{first.upper()} {_SET_FORMS[name]}.'
    # Step 5: a setting in the door's bounds
    if name in BOUND_SETTINGS:
        return f"{first.upper()} of {name} changes the door's bounds."
    return None


def _session_lock(statement: Statement) -> str:
    """The name of a session-level advisory-lock function the statement calls; ``''`` for none."""
    for index in range(len(statement) - 1):
        if statement._kinds[index] not in (_W, _Q) or statement.punct(index + 1) != '(':
            continue
        # A word folds to lower case; a quoted identifier is case-sensitive, as PostgreSQL names functions
        name = statement.name(index)
        if name in SESSION_ADVISORY_LOCKS:
            return name
    return ''


def refuse_statement(statement: Statement, *, read_path: bool, in_transaction: bool) -> None:
    """
    Refuse a statement the door's rules do not take on this path (see the module docstring).

    Args:
        statement: The call's one statement.
        read_path: The read, explain or cursor path (False: execute).
        in_transaction: Whether the door's own transaction is open on the handle.

    Raises:
        StatementError: The statement, with words naming the rule.
    """
    # Step 1: a transaction is ended or opened only by the door's own begin, commit and rollback
    if _ends_transaction(statement):
        raise StatementError(
            'This door refuses statements that end or open a transaction (COMMIT, ROLLBACK, END, ABORT, BEGIN, '
            'START TRANSACTION, PREPARE TRANSACTION, COMMIT/ROLLBACK PREPARED): use its begin, commit and rollback.'
        )
    # Step 2: savepoints belong to the door's own transaction, and never to a read
    if _savepoint_form(statement):
        if read_path:
            raise StatementError('A read, explain or cursor takes no SAVEPOINT, RELEASE or ROLLBACK TO.')
        if not in_transaction:
            raise StatementError(
                'SAVEPOINT, RELEASE and ROLLBACK TO run only inside the transaction begin opened on this door.'
            )
    # Step 3: the door's bounds and the session's identity
    bounds = _changes_bounds(statement)
    if bounds is not None:
        raise StatementError(f'This door refuses it: {bounds}')
    # Step 4: a lock that would outlive the transaction
    lock = _session_lock(statement)
    if lock:
        raise StatementError(
            f'This door refuses {lock}(): a session-level advisory lock outlives the transaction. Use the '
            'transaction-level form (pg_advisory_xact_lock and its kin), which ends with it.'
        )
    # Step 5: a read takes no procedure and no anonymous block
    if read_path and statement.first_keyword in ('call', 'do'):
        raise StatementError('A read, explain or cursor takes no CALL or DO.')
    # Step 6: EXECUTE of a prepared statement, while EXECUTE_REFUSED holds (Rod's decisions item 53)
    if EXECUTE_REFUSED and statement.first_keyword == 'execute':
        raise StatementError(
            'This door refuses EXECUTE of a prepared statement: send the statement itself (with $1..$n and its '
            'values) instead. A prepared statement does not survive the connection pooler from one call to the next.'
        )


__all__ = [
    'BOUND_SETTINGS',
    'DIALECTS',
    'MAX_STATEMENT_CHARS',
    'NUMBER',
    'PARAM',
    'PUNCT',
    'QUOTED',
    'RETURNING_NAME',
    'RETURNING_ROW_BYTES',
    'RETURNING_TOTAL_BYTES',
    'EXECUTE_REFUSED',
    'ROWS_CURSOR',
    'ROWS_FETCH',
    'ROWS_NONE',
    'ROWS_RETURNING',
    'SEMICOLON',
    'SESSION_ADVISORY_LOCKS',
    'STRING',
    'WORD',
    'Statement',
    'StatementError',
    'Token',
    'driver_sql',
    'fetch_statement',
    'first_keyword',
    'one_statement',
    'one_wire_statement',
    'parse_statement',
    'refuse_statement',
    'returning_statement',
    'row_route',
    'statement_count',
    'transaction_verb',
]
