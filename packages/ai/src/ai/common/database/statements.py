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
One statement per call: the database door's statement scanner, its rules, and the text it sends (R7).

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

How a PostgreSQL statement's rows are read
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
  ever read whole. Its query is wrapped in a byte guard (below).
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
- :data:`ROWS_DECLARE`: a node's own ``DECLARE name CURSOR FOR <query>``:
  its query given the chunk guard (:func:`declare_plan`,
  :func:`declare_statement`, :func:`chunk_guard`), NO SCROLL, unless it locks
  rows (FOR UPDATE / SHARE), may be simply updatable
  (:func:`_simply_updatable`), is BINARY or is SCROLL: left as written, so
  ``UPDATE ... WHERE CURRENT OF`` and backward fetches keep working, and
  fetched one row at a time. One declared with neither SCROLL nor NO SCROLL
  is declared as written first; the database door wraps it only when
  PostgreSQL made it NO SCROLL (its plan cannot scan backward), and keeps it
  as written, fetched one row at a time, when PostgreSQL lets it scroll:
  declaring such a cursor NO SCROLL makes it fast through the door.
- :data:`ROWS_FETCH`: a FETCH from a cursor the node declared itself
  (:func:`fetch_plan`): read by the database door as FETCHes of the same
  cursor (:func:`fetch_text`) in logical rows (a chunked row's chunks are one
  row), or one row at a time on a cursor it did not guard.
- :data:`ROWS_NONE`: a statement the grammar gives no rows (DML without
  RETURNING, DDL, SET, MOVE, CLOSE, a ``SELECT ... INTO``) or one row of a
  utility (``SHOW``, ``CALL``, an ``EXPLAIN``'s plan): sent as it is. EXECUTE
  of a prepared statement is refused (:data:`EXECUTE_REFUSED`); were it
  allowed it would come here, unbounded.

The byte guards make the SERVER bound what it sends. A query is described
first (:func:`describe_statement`, ``LIMIT 0``: its columns, nothing run),
then read under a guard that renames its columns by position and computes
each row's size once. A read, whose whole result must fit the cap:
:func:`null_guard`, a row's values sent NULL with a flag once the result's
running size passes the cap. A cursor, read page by page with no cap on its
total (the door's own and a node's DECLARE): :func:`chunk_guard`, no window
and no row buffered ahead (a FETCH's own result is kept in the portal's
store, which the database door sizes under work_mem); a row over the cap is
sent NULL with the flag, a row whose text is larger than a chunk is sent as
chunks of its text, so every row on the wire, and so every FETCH, is
bounded. An over-cap row's data never
goes on the wire. DML ... RETURNING cannot be described without running it, so it
keeps :func:`cumulative_guard` (its whole-row size, no row sent past the
crossing one, which is sent whole). An UPDATE or DELETE ... WHERE CURRENT OF
touches one row and is sent as written.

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
  (a dotted name, ``myapp.x``, even ``statement_timeout.x``) is no bound.
  The database door takes ``SET TRANSACTION <modes>`` (:func:`set_transaction_modes`)
  and ``BEGIN``/``START TRANSACTION <modes>`` (:func:`begin_modes`) as its own
  begin's modes before these rules see them; ``lock_timeout`` is the node's own;
- ``SAVEPOINT``, ``RELEASE`` and ``ROLLBACK TO`` outside the door's own
  transaction (inside one, on ``execute``, R10's ``PipeConnection`` maps them
  onto its managed savepoints);
- a call of a session-level advisory-lock function
  (:data:`SESSION_ADVISORY_LOCKS`), matched as a name token followed by
  ``(``, with or without ``pg_catalog.``: such a lock outlives the
  transaction, and under a transaction pooler it stays on a server connection
  the next client gets. The transaction-level forms (``pg_advisory_xact_lock``
  ...) end with the transaction and stay allowed;
- what changes the tenant's account, in every form: ``ALTER
  ROLE``, ``ALTER USER`` (not ``ALTER USER MAPPING FOR``, a foreign server's
  mapping), ``ALTER GROUP``, ``ALTER DATABASE``, ``DROP OWNED`` and
  ``REASSIGN OWNED``;
- ALTER SYSTEM ... SET or RESET of a bound setting, or ... RESET ALL: a
  default every later session gets;
- a ``SET`` clause of a bound setting on ``CREATE [OR REPLACE] FUNCTION`` or
  ``PROCEDURE``, or on ``ALTER FUNCTION``, ``PROCEDURE`` or ``ROUTINE``: the
  function would run every call under it (``SET work_mem = '1GB'``); its
  ``RESET`` and the SET of any other setting stay the node's;
- set_config() of a bound setting, or whose first argument is no plain
  string literal (the door cannot tell which setting it changes);
- in a ``CREATE`` or ``ALTER`` statement, set_config, a session-level
  advisory lock or a function that runs a query given as text named as a
  function the database calls itself (``key = name`` with no ``(``: an
  aggregate's SFUNC, FINALFUNC, COMBINEFUNC and its other support
  functions, an operator's FUNCTION): the call happens with arguments the
  door never reads (``CREATE AGGREGATE cfg(text, boolean) (SFUNC =
  set_config, STYPE = text, INITCOND = 'work_mem')``).

on a PostgreSQL target (every one is a RocketRide-hosted database), on every
path, ``DO``, ``CREATE [OR REPLACE] FUNCTION`` and ``PROCEDURE`` (bodies these
rules do not read) and an ``UPDATE`` of ``pg_settings`` (PostgreSQL sets what it
names); on the read, explain and cursor paths also ``SAVEPOINT``, ``RELEASE``,
``ROLLBACK TO``, ``CALL`` and ``DO``; and, while :data:`EXECUTE_REFUSED` holds, ``EXECUTE``
of a prepared statement on every path, also behind ``EXPLAIN [ANALYZE]`` and
as ``CREATE TABLE ... AS EXECUTE``. Each refusal is a ``ValueError`` whose
words name the rule.

What a volatile function can still do in a read
===============================================

A read (and an explain, and a cursor) runs as one statement inside the door's
own READ ONLY transaction block, which is always rolled back. What a function
can still do there rests on these PostgreSQL facts:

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
  user) pair, so a leaked session value could reach only later sessions of
  the same database user, and none does: every door unit and transaction
  starts with :func:`session_reset` (RESET ALL among it), so a session
  value lasts for the unit or transaction that set it. The bounds the door
  does not pin with ``SET LOCAL`` (the memory settings, work_mem among them,
  idle_session_timeout, transaction_timeout) are held by the refusals above
  instead, and the next opening's RESET ALL puts back any session value.
"""

from __future__ import annotations

import re
import secrets
import time
from array import array
from dataclasses import dataclass
from typing import Any, Callable, Dict, FrozenSet, Iterable, Iterator, List, Optional, Sequence, Tuple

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
#: scanned. As measured, the longest statement any node sends is an insert lane's batch: SQLAlchemy's
#: insertmanyvalues puts at most 32,700 bound values in one INSERT (insertmanyvalues_max_parameters; SQLite's
#: dialect 999), each a placeholder of at most 8 characters with its separator (``$32700, ``), about 270,000
#: characters with the column list. DDL, the execute tool's and sql-ui's one statement per call, and the vector
#: and graph doors' own statements are far shorter. Bound values never count: they travel apart from the text.
MAX_STATEMENT_CHARS = 1_000_000

# ==== The rules' words =======================================================

#: The session settings the database door pins with ``SET LOCAL`` first in every transaction it runs (proven on
#: PostgreSQL 18.3), in order, as ``(name, value as SQL)``: each one changes what the door parses,
#: sizes or promises, and a tenant can set ANY of them as a role default (``ALTER ROLE CURRENT_USER SET ...``),
#: which every door session of that tenant inherits, other callers' included. ``SET LOCAL`` survives transaction
#: pooling. standard_conforming_strings and client_encoding: how the scanner and psycopg2 read the text.
#: IntervalStyle: psycopg2's interval caster reads only ``postgres`` (under sql_standard or postgres_verbose
#: '-1 day 02:03:04' came back as +1 day). DateStyle: its date and timestamp casters read ISO. bytea_output: the
#: door's bytea shaper reads hex. extra_float_digits: 1, the shortest text that reads back as the same float.
#: Deliberately the node's own, never pinned: TimeZone (a timestamptz is shaped with the offset its text carries,
#: so the instant is the same in any zone, as develop's caster read it); search_path (every name in the door's own
#: SQL is schema-qualified); row_security (a semantic of the node's own data); lock_timeout (the
#: node's own wait: its SQL may set it, ``SET LOCAL lock_timeout`` inside its transaction as develop allowed, and no
#: wait outlasts the operation's time left, since every statement the door sends goes after ``SET LOCAL
#: statement_timeout`` of that time, which ends the wait first, as a timeout, when it is the shorter).
#: The transaction's isolation, READ ONLY and DEFERRABLE are begin's (:class:`TransactionModes`). statement_timeout,
#: idle_in_transaction_session_timeout and client_connection_check_interval are the door's own bounds, set with
#: the same batch; transaction_read_only is set by the door per path (on for its reads, off where it writes).
PINNED_SETTINGS: Tuple[Tuple[str, str], ...] = (
    ('standard_conforming_strings', 'on'),
    ('client_encoding', "'UTF8'"),
    ('IntervalStyle', "'postgres'"),
    ('DateStyle', "'ISO, MDY'"),
    ('bytea_output', "'hex'"),
    ('extra_float_digits', '1'),
    # What PostgreSQL's BEGIN reads for the transaction it opens: bound, so no node can leave one
    # for the next caller, and stated in every door opening (session_reset's SET TRANSACTION) whatever was left
    ('default_transaction_isolation', "'read committed'"),
    ('default_transaction_read_only', 'off'),
    ('default_transaction_deferrable', 'off'),
)

#: Settings a node may not SET or RESET: the door's bounds, its lexing, who it is, and every pinned setting
#: (:data:`PINNED_SETTINGS`).
BOUND_SETTINGS: FrozenSet[str] = frozenset(
    {
        # What the door's shapers read: pinned first in every transaction, never changed after
        'intervalstyle',
        'datestyle',
        'bytea_output',
        'extra_float_digits',
        'statement_timeout',
        'idle_in_transaction_session_timeout',
        'transaction_read_only',
        'default_transaction_read_only',
        'transaction_isolation',
        # Read by PostgreSQL's BEGIN, before any door statement of the next caller's transaction:
        # the isolation and DEFERRABLE a transaction opens with, and (PostgreSQL 17+) the timeout it opens under
        'default_transaction_isolation',
        'default_transaction_deferrable',
        'transaction_timeout',
        # The server's memory per sort, hash, maintenance and decoding step: the door's PostgreSQL targets are shared
        # servers (targets.py: every postgresql Target is a broker DSN), whose memory every caller shares. Not pinned:
        # each opening's RESET ALL leaves them at the role's or database's default. Every change of them is refused:
        # SET, SET LOCAL, RESET, set_config, an UPDATE of pg_settings, ALTER ROLE / DATABASE ... SET, a function's or
        # procedure's own SET clause, and set_config named as a support function; and on a PostgreSQL target no DO
        # and no CREATE FUNCTION or PROCEDURE, whose bodies the rules do not read (refuse_statement)
        'work_mem',
        'hash_mem_multiplier',
        'maintenance_work_mem',
        'temp_buffers',
        'logical_decoding_work_mem',
        # A session's idle limit (PostgreSQL 14+): set as a role default, it would end every later session of the
        # tenant role, other callers' included
        'idle_session_timeout',
        'session_authorization',
        'role',
        'standard_conforming_strings',
        'client_encoding',
        # How the server's scanner reads a literal (scan.l reads three settings: standard_conforming_strings,
        # backslash_quote, escape_string_warning): with them a backslash in '...' escapes, so a value psycopg2
        # quoted could end a string early
        'backslash_quote',
        'escape_string_warning',
        # How often the server checks that its client is still there while a statement runs (PostgreSQL 14+): the
        # database door sets it in every transaction it runs, so a statement whose client the door cut off (the
        # watchdog's or a close's socket shut, after psycopg2's cancel did not land) is ended by the server;
        # set to 0, such a statement would run to its end
        'client_connection_check_interval',
    }
)

#: The session-level advisory-lock functions: a lock they take outlives the transaction.
SESSION_ADVISORY_LOCKS: FrozenSet[str] = frozenset(
    {'pg_advisory_lock', 'pg_advisory_lock_shared', 'pg_try_advisory_lock', 'pg_try_advisory_lock_shared'}
)

#: What the PostgreSQL doors send to clear the session they run on of every object an earlier client of the same
#: server connection could have left (proven behind PgBouncer in transaction mode: a held cursor, a temporary
#: table that shadows a real one in an unqualified query, a prepared statement, a LISTEN, a session advisory lock),
#: as one ``;``-chain. It is DISCARD ALL less the parts PostgreSQL refuses or the door does not want inside a
#: transaction block: DISCARD ALL itself "cannot be executed inside a transaction block" (the DISCARD page; discard.c
#: calls PreventInTransactionBlock for ALL only), and each statement here runs inside one, in a READ ONLY one too
#: (utility.c classes CLOSE, DEALLOCATE, DISCARD and UNLISTEN as backend-local, allowed in a read-only transaction).
#: ``SET SESSION AUTHORIZATION DEFAULT`` and ``RESET ALL`` are :func:`session_reset`'s, sent BEFORE the door's
#: pins (a RESET after a SET LOCAL would undo it). Left out: ``DISCARD PLANS`` (no plan is visible to another
#: client, and it would replan every cached plpgsql statement in every unit). Sent at the start of every unit or transaction the doors
#: run, after the session pins and before the node's first statement, folded into the message the door already sends
#: there; and before a COMMIT where the door sends a statement anyway, so a held cursor or a temporary table does not
#: sit on the server connection until the pooler retires it. Every function is pg_catalog's (the node owns the
#: search_path). The advisory locks are released by a SELECT that returns NO row: pg_advisory_unlock_all()
#: in FROM (volatile, so it runs), its void value never NULL, so ``IS NULL`` keeps no row and the planner cannot fold
#: the test away. A row would pass through the PostgreSQL gate, which takes byte-pool memory for every DataRow:
#: under memory pressure the opening message would wait the pool's bound and be flagged, where a message of SETs and
#: utilities never waits.
SESSION_CLEAR = (
    'CLOSE ALL; DEALLOCATE ALL; UNLISTEN *; '
    'SELECT FROM pg_catalog.pg_advisory_unlock_all() AS rr_unlock(v) WHERE rr_unlock.v IS NULL; '
    'DISCARD TEMP; DISCARD SEQUENCES'
)

#: The session settings back to the role's and database's defaults: a session-level
#: SET an earlier client of the pooled server connection left (search_path above all, work_mem, row_security, a
#: role a function set with set_config('role', ...)) never reaches this one. Sent first in every unit or transaction,
#: after only the statement that must open it (``SET TRANSACTION READ ONLY``, ``SET LOCAL transaction_read_only =
#: off``; RESET ALL leaves the transaction_* settings alone, GUC_NO_RESET_ALL) and BEFORE the door's pins and
#: bounds, which a RESET would undo. RESET ROLE and RESET SESSION AUTHORIZATION are named because RESET ALL skips
#: both (GUC_NO_RESET_ALL); the door's rules refuse SET ROLE and SET SESSION AUTHORIZATION, but a function body is not
#: scanned, and a role the tenant is a member of can be set from one. Every value it resets is one a fresh session of
#: the role would start with, which is what the door's pins were written against.
SESSION_RESET = 'RESET SESSION AUTHORIZATION; RESET ROLE; RESET ALL'

#: The settings a transaction pooler tracks per client and libpq reads from each ParameterStatus (PgBouncer: its
#: five, and IntervalStyle by its default track_extra_parameters). RESET ALL puts them to the SERVER connection's
#: startup values, not this client's: proven behind PgBouncer 1.26.1, where a committed RESET ALL turned the client's
#: application_name into '' for libpq and the pooler alike. :func:`session_reset` sets each back, in the same message,
#: to the value libpq holds for the client.
POOLER_TRACKED = (
    'client_encoding',
    'DateStyle',
    'TimeZone',
    'standard_conforming_strings',
    'application_name',
    'IntervalStyle',
)

#: A tracked value :func:`session_reset` writes back as a literal: letters, digits and the punctuation a time zone,
#: a date style or an application name use. Never a quote, a backslash or ``%`` (psycopg2 interpolates the doors'
#: bounds with ``%s``); a value outside it is left as RESET ALL made it.
_TRACKED_VALUE = re.compile(r'[\w ,:+\-./()@]*')


def transaction_head(modes: Optional['TransactionModes'] = None) -> str:
    """
    The isolation and DEFERRABLE every door transaction states, first.

    psycopg2's BEGIN opens the transaction with the session's
    default_transaction_isolation and default_transaction_deferrable, read
    before any statement of the door's, and RESET ALL leaves the running
    transaction's own alone; so each opening says them itself, before any
    statement that takes a snapshot: READ COMMITTED and NOT DEFERRABLE,
    or the node's own begin modes. Read-write or READ ONLY is the opening's
    own first statement.

    Args:
        modes: The node's transaction modes; None or unnamed: READ COMMITTED, NOT DEFERRABLE.

    Returns:
        ``SET TRANSACTION ISOLATION LEVEL <level>, [NOT] DEFERRABLE``.
    """
    isolation = (modes.isolation if modes is not None and modes.isolation else 'read committed').upper()
    deferrable = 'DEFERRABLE' if modes is not None and modes.deferrable else 'NOT DEFERRABLE'
    return f'SET TRANSACTION ISOLATION LEVEL {isolation}, {deferrable}'


def session_reset(
    parameter_status: Optional[Callable[[str], Optional[str]]] = None, modes: Optional['TransactionModes'] = None
) -> str:
    """
    The session reset for one connection: the transaction's isolation, :data:`SESSION_RESET`, the tracked settings set back.

    Args:
        parameter_status: The pooler-tracked settings' values to set back: the database door gives those its
            connection opened with (a node's session SET of TimeZone lasts one unit too), the
            vector and graph doors libpq's view; None (or a lookup that fails) sets nothing back.
        modes: The node's transaction modes for :func:`transaction_head`; None for a door transaction's own.

    Returns:
        One ``;``-chain, with no ``%`` and no quote but the literals' own.
    """
    parts = [transaction_head(modes), SESSION_RESET]
    for name in POOLER_TRACKED:
        try:
            value = parameter_status(name) if parameter_status is not None else None
        except Exception:
            value = None
        if isinstance(value, str) and _TRACKED_VALUE.fullmatch(value):
            parts.append(f"SET {name} = '{value}'")
    return '; '.join(parts)


#: Functions that run a query given as text, which the door's rules never see (a session
#: lock inside the text would reach the server unread). PostgreSQL's own:
#: ``query_to_xml``, ``query_to_xmlschema``, ``query_to_xml_and_xmlschema`` (SQL/XML) and ``ts_stat`` (full text
#: search). Extensions a database may have installed: ``dblink``, ``dblink_exec``, ``dblink_open``,
#: ``dblink_send_query`` (dblink, which also reaches other databases), ``crosstab``, ``crosstab2``..``crosstab4``
#: and ``connectby`` (tablefunc), ``xpath_table`` (xml2) and ``pg_background_launch`` (pg_background). Read and
#: left alone: ``table_to_xml``, ``schema_to_xml``, ``database_to_xml`` and ``cursor_to_xml`` read a table,
#: a schema or an open cursor by name and run no text the node wrote.
QUERY_TEXT_FUNCTIONS: FrozenSet[str] = frozenset(
    {
        'query_to_xml',
        'query_to_xmlschema',
        'query_to_xml_and_xmlschema',
        'ts_stat',
        'dblink',
        'dblink_exec',
        'dblink_open',
        'dblink_send_query',
        'crosstab',
        'crosstab2',
        'crosstab3',
        'crosstab4',
        'connectby',
        'xpath_table',
        'pg_background_launch',
    }
)

#: Functions that run a query given as text in one form only, by their argument count: ``ts_rewrite(query,
#: select)`` runs its second argument; ``ts_rewrite(query, target, substitute)`` runs nothing.
_QUERY_TEXT_BY_ARITY: Dict[str, int] = {'ts_rewrite': 2}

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

# ==== How a statement's rows are read ========================================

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

#: The prefix of the door's own CTE around a statement whose rows ``DECLARE`` cannot take (its suffix random, R479).
RETURNING_NAME = 'rr_returning'

#: A node's ``DECLARE name CURSOR FOR <query>``: its query is given the chunk guard (:func:`declare_statement`).
ROWS_DECLARE = 'declare'

# ---- The byte guards ---------------------------------------------------------
#
# A query whose rows the door reads is wrapped so the SERVER bounds the bytes it sends. Its rows are a FROM item
# aliased GUARD_ALIAS, and each row's size is octet_length((rr_q.*)::text): ``rr_q.*`` names the whole row of the
# FROM item whatever the query's own columns are called (PostgreSQL resolves ``name.*`` to the range variable
# first; a column of that name cannot shadow it). The guard's two columns come LAST, named with a per-call
# random suffix (guard_suffix), and the reader strips them by position, so a query's own column of any name
# neither collides with them nor is read in their place. A window with no ORDER BY over a subquery keeps the
# subquery's order: PostgreSQL's executor runs it as a SubqueryScan under a WindowAgg, which sorts nothing.

#: The alias of the rows a guard reads.
GUARD_ALIAS = 'rr_q'

#: The prefixes of the guard's columns: the row's size as text, the running size of the rows up to it (the
#: cumulative guard), and the largest row of it and the rows after it (the paging guard's lookahead).
GUARD_ROW = 'rr_row_'
GUARD_TOTAL = 'rr_total_'
GUARD_AHEAD = 'rr_ahead_'
#: The prefix of the paging guard's near lookahead: the size of the next few rows (a smaller FETCH's bound).
GUARD_NEAR = 'rr_near_'

#: The prefixes of the chunk guard's columns (:func:`chunk_guard`): which part of its row a row on the wire is (0:
#: the whole row), how many parts the row has (on its first part), the byte length of each column's text (on its
#: first part; -1 for NULL), and the part's bytes (base64); and of its internal column, the row's text as bytes.
GUARD_PART = 'rr_part_'
GUARD_PARTS = 'rr_parts_'
GUARD_LENS = 'rr_lens_'
GUARD_CHUNK = 'rr_chunk_'
GUARD_BYTES = 'rr_bytes_'


def near_rows(ahead: int) -> int:
    """The paging guard's near lookahead for a lookahead of ``ahead`` rows: a tenth of it, at least one."""
    return max(1, ahead // 10)


#: The first keywords of a data-modifying statement: rows only through a RETURNING clause.
_DML_WORDS: FrozenSet[str] = frozenset({'insert', 'update', 'delete', 'merge'})

#: Whether EXECUTE of a prepared statement is refused on every path. Under PgBouncer's transaction pooling a
#: prepared statement does not survive from one call to the next, and its rows could not be bounded before they are
#: read. Set to False, EXECUTE is sent as it is (ROWS_NONE).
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


def _continues_string(statement: Statement, index: int) -> bool:
    """
    Whether a quoted literal put where the token at ``index`` stands would continue the string before it.

    The token before it is a quoted string (``'...'`` in any of its forms; a
    dollar quote never continues), and a ``'`` at the token's position would
    continue it by :func:`_continuation`: only whitespace holding a newline,
    and ``--`` comments, between them.
    """
    if index == 0 or statement._kinds[index - 1] != _S:
        return False
    previous_end = statement.span(index - 1)[1]
    if statement.text[previous_end - 1] != "'":
        return False
    gap = statement.text[previous_end : statement.span(index)[0]]
    return _continuation(gap + "'", 0) >= 0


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

    On PostgreSQL a placeholder on a line after a quoted string, with only
    whitespace and ``--`` comments between them, is refused: psycopg2 puts
    the value there as a quoted literal, and a quoted string continued across a newline is ONE string read in the first
    one's mode (scan.l's ``xqs``), so after ``E'a'`` the value's own ``\\'``
    would escape its quote and the rest of the value would run as code. The
    test is the scanner's own continuation rule: would a ``'`` where the
    placeholder stands continue the string? PostgreSQL refuses a string
    followed by a parameter as a syntax error anyway, so nothing that runs
    today is lost.

    Args:
        statement: The statement (:func:`parse_statement`).
        params: The values of ``$1..$n``, or None.
        dialect: ``postgresql`` or ``sqlite``.

    Returns:
        ``(text, values)``: values a dict (PostgreSQL), a tuple (SQLite), or None.

    Raises:
        StatementError: A placeholder ``$0``, past the values given, or (PostgreSQL) on the line after a string.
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
        if dialect == 'postgresql' and _continues_string(statement, index):
            raise StatementError(
                f'The SQL has ${number} on the line after a quoted string, with nothing but whitespace or -- '
                'comments between them: a $n on the line after a string would be read as part of that string. '
                'Put an operator or a comma between them (PostgreSQL refuses a string followed by a parameter).'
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


#: Tokens of the wire text's statement kept for the rules that read a statement's first words (SET SESSION name.x
#: is the longest they read); the rules on calls read every token as it streams past.
_HEAD_TOKENS = 8

#: Tokens the wire re-check reads between giving up the interpreter (a frame-sized bound array
#: is millions of tokens, a long scan for one call). The check runs on a door worker: every this
#: many tokens it sleeps for zero seconds, which hands the interpreter to any other thread waiting for it, and looks
#: at its operation's deadline. A long check costs its own operation its own time, nobody else's, and nothing is
#: refused for its length (bound lists of numbers never reach it at all: wire_check_values).
WIRE_YIELD_TOKENS = 10_000


class WireCheckTimedOut(StatementError):
    """The wire re-check of a statement ran past its operation's deadline: nothing was sent (a timeout, not a refusal)."""


#: The scalar types psycopg2 writes as a number, a bool or NULL: no quote, no semicolon, no comment can come of
#: them, so a list of only these cannot change the statement's shape however long it is.
_PLAIN_SCALARS = (bool, int, float, type(None))


def _plain(value: Any) -> bool:
    """Whether a bound value is a number, a bool, NULL, or a list or tuple of only those (nested), any length."""
    if isinstance(value, _PLAIN_SCALARS) or type(value).__name__ == 'Decimal':
        return True
    if isinstance(value, (list, tuple)):
        return all(_plain(item) for item in value)
    return False


def wire_check_values(values: Any) -> Any:
    """
    The bound values as the wire re-check reads them: each list of only numbers, bools and NULLs stood in for by one element.

    psycopg2 writes a list as ``ARRAY[...]`` of its elements and a number,
    bool or NULL as plain digits or words: nothing in such a list can open a
    string, end the statement or start a comment, so its length cannot change
    what :func:`one_wire_statement` reads. Standing it in for by its first
    element (an empty list stays empty) keeps the shape the scanner sees and
    drops the millions of tokens a frame-sized ``int[]`` made. Every other
    value (strings, bytes, dates, lists holding any of them) is checked as
    it is. The values sent are the node's own, untouched.

    Args:
        values: The values bound: a sequence, a mapping, or None.

    Returns:
        The values to mogrify for the check.
    """

    def stand_in(value: Any) -> Any:
        # A plain list keeps its type and its first element, stood in for in turn (a nested array's inner lists
        # too), so its shape is what psycopg2 writes, at a length of one at every level
        if isinstance(value, (list, tuple)) and value and _plain(value):
            return type(value)([stand_in(value[0])])
        return value

    if values is None:
        return None
    if isinstance(values, dict):
        return {key: stand_in(value) for key, value in values.items()}
    if isinstance(values, (list, tuple)):
        return type(values)(stand_in(value) for value in values)
    return values


def one_wire_statement(
    text: str,
    dialect: str,
    first_keyword: str,
    *,
    read_path: bool = True,
    in_transaction: bool = False,
    rules: bool = True,
    deadline: Optional[float] = None,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """
    Check the text exactly as it goes on the wire: one statement, the first keyword the door read, and the rules.

    The backstop under :func:`driver_sql`: PostgreSQL's text is psycopg2's
    ``mogrify`` of it (the values in place, quoted by the driver); SQLite's is
    the text sent, its values bound apart. Whatever the driver did to the
    text, a second statement, another statement than the one judged, or
    anything :func:`refuse_statement`'s rules refuse on the same path (a
    session lock, a query run from text) is refused before anything is sent
    (a value that continued a string would be read as code).

    The text is not held to :data:`MAX_STATEMENT_CHARS` (bound values make it
    longer). It is read once, by the full scanner, with no token kept but
    the statement's first :data:`_HEAD_TOKENS`: memory stays flat, and the
    time is the scanner's per token (a 48 MB string literal is a handful of
    tokens; a bound array of millions of strings is that many). Every
    :data:`WIRE_YIELD_TOKENS` tokens it gives up the interpreter to any
    other thread waiting for it and looks at ``deadline``: a long check takes
    its own operation's time, never another caller's, and none is refused
    for its length.

    Args:
        text: The text the driver sends.
        dialect: ``postgresql`` or ``sqlite``.
        first_keyword: The first keyword of the statement as the door read it (``''`` for none).
        read_path: The path's rules: the read, explain and cursor paths' (True, the strictest) or execute's.
        in_transaction: Whether the door's own transaction is open (False, the strictest).
        rules: Whether the door's rules run on the wire text (the doors' paths, True). False is the CHECK ONLY:
            one statement, its first keyword the one read, text the scanner reads; nothing of the door's rules
            (transaction control, bound settings, EXECUTE, set_config, query-text functions, session locks).
            R10's customer-database connections call it so: on a customer's own database those
            statements are the customer's business, and R10 never ran the door's rules.
        deadline: When the operation's time ends, on ``clock``; None for no deadline.
        clock: The clock ``deadline`` is on.

    Raises:
        WireCheckTimedOut: The check ran past ``deadline`` (nothing was sent).
        StatementError: Not exactly one statement, another first keyword, a statement the rules refuse (with
            rules), or text the scanner cannot read.
    """
    _check_text(text)
    nested = _nested(dialect)
    count, open_ = 0, False
    kinds, starts, ends = bytearray(), array('q'), array('q')

    def tokens() -> Iterator[Tuple[int, int, int]]:
        # Every token once, past its statement count; the first statement's first few kept for the rules. Every
        # WIRE_YIELD_TOKENS the interpreter is handed to any thread waiting for it, and the deadline looked at
        nonlocal count, open_
        read = 0
        for kind, start, end in _lex(text, nested):
            read += 1
            if read % WIRE_YIELD_TOKENS == 0:
                time.sleep(0)
                if deadline is not None and clock() >= deadline:
                    raise WireCheckTimedOut(
                        'The SQL as the driver would send it, its values in place, was still being checked when '
                        "the operation's time ran out: nothing was sent."
                    )
            if kind == _SEMI:
                if open_:
                    count, open_ = count + 1, False
                continue
            if count == 0 and len(kinds) < _HEAD_TOKENS:
                kinds.append(kind)
                starts.append(start)
                ends.append(end)
            open_ = True
            yield kind, start, end

    # Step 1: the calls the rules refuse, read as the tokens stream past; the check only reads them to count
    if rules:
        refusal = _call_refusal(text, tokens(), nested)
        if refusal:
            raise StatementError(refusal)
    else:
        for _ in tokens():
            pass
    count += 1 if open_ else 0
    # Step 2: one statement, the one the door judged
    keyword = text[starts[0] : ends[0]].translate(_ASCII_LOWER) if kinds and kinds[0] == _W else ''
    if count != 1 or keyword != first_keyword:
        raise StatementError(
            f'The SQL as the driver would send it, its values in place, reads as {count} statement(s) starting '
            f'with "{keyword}", not the one "{first_keyword}" statement this door read: nothing was sent.'
        )
    # Step 3: the rules that read a statement's first words, on the path the statement was judged for
    if not rules:
        return
    refuse_statement(
        Statement(text, dialect, bytes(kinds), starts, ends), read_path=read_path, in_transaction=in_transaction
    )


# ==== How a statement's rows are read ========================================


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
    How the door reads what a PostgreSQL statement sent to ``execute`` returns.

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
        top = list(_top_level(statement, main))
        returning = any(statement.word(index) == 'returning' for index in top)
        # UPDATE / DELETE ... WHERE CURRENT OF c touches the cursor's one row, and PostgreSQL may refuse CURRENT OF
        # inside the RETURNING wrapper's WITH: sent as written, bounded by its one row
        current_of = any(statement.word(index) == 'current' and statement.word(index + 1) == 'of' for index in top)
        return ROWS_RETURNING if returning and not current_of else ROWS_NONE
    # Step 3: DDL and the utilities that return no rows, or one; a FETCH from the node's own cursor, held to the cap
    if main == 0 and first == 'declare':
        return ROWS_DECLARE
    if main == 0 and first in _NO_ROWS_FIRST:
        return ROWS_NONE
    if main == 0 and first == 'fetch':
        return ROWS_FETCH
    # Step 4: SELECT ... INTO creates a table and returns nothing
    if first == 'select' and _select_into(statement, main):
        return ROWS_NONE
    # Step 5: a query beside a data-modifying WITH: DECLARE refuses it, so it is wrapped too; else DECLARE
    return ROWS_RETURNING if modifying_head else ROWS_CURSOR


def returning_statement(
    statement: Statement, limit: int, *, max_bytes: Optional[int] = None, suffix: Optional[str] = None
) -> Statement:
    """
    A :data:`ROWS_RETURNING` statement wrapped so libpq holds at most ``limit`` of its rows.

    ``WITH rr_returning_<s> AS (<statement>) SELECT * FROM rr_returning_<s> LIMIT
    <limit>``; a statement with a WITH list of its own keeps it in front, and
    its main statement becomes the last CTE (a data-modifying statement in
    WITH must sit at the top level). Its placeholders are kept for
    :func:`driver_sql`.

    With ``max_bytes`` the rows are bounded in bytes on the server as well:
    the CTE's rows read through :func:`cumulative_guard`
    (``FROM rr_returning AS rr_q``, each row measured as ``(rr_q.*)::text``,
    so a RETURNING column named ``rr_returning`` measures nothing in the
    row's place), then ``LIMIT``. Nothing past the row whose running
    size passes the cap is sent; that row is sent whole and refused as it is
    read. The data-modifying statement still runs to its end on the server.

    Args:
        statement: The statement, :data:`ROWS_RETURNING` by :func:`row_route`.
        limit: The most rows to read: the cap plus one, so an overflow is seen.
        max_bytes: The byte cap of the result, or None for rows only.
        suffix: The guard columns' suffix (:func:`guard_suffix`; a new one when None).

    Returns:
        The wrapped statement.
    """
    text = statement.text
    main = _with_main(statement) if statement.word(0) == 'with' else None
    # The CTE's name carries the statement's random suffix, as the guard's columns do, so a node's own CTE of
    # any name never meets it (R479: a WITH rr_returning of the node's was refused as a duplicate)
    suffix = suffix or guard_suffix()
    name = f'{RETURNING_NAME}_{suffix}'
    if max_bytes is None:
        tail = f' SELECT * FROM {name} LIMIT {int(limit)}'
    else:
        tail = f' {cumulative_guard(name, max_bytes, suffix)} LIMIT {int(limit)}'
    if main:
        head, body = text[: statement.span(main - 1)[1]], text[statement.span(main)[0] :]
        wrapped = f'{head}, {name} AS ({body}){tail}'
    else:
        wrapped = f'WITH {name} AS ({text}){tail}'
    return _parse(wrapped, statement.dialect)


def guard_suffix() -> str:
    """A suffix for one statement's guard columns: random, so no query's own column can be named like them."""
    return secrets.token_hex(6)


def _row_size() -> str:
    """One row's size, as the text of the whole row: ``octet_length((rr_q.*)::text)``."""
    return f'pg_catalog.octet_length(({GUARD_ALIAS}.*)::pg_catalog.text)'


def _op(symbol: str) -> str:
    """
    An operator of the door's own SQL, named in pg_catalog: ``OPERATOR(pg_catalog.<symbol>)``.

    A node owns its session's search_path and may create operators in its
    own schema: ``CREATE OPERATOR public.<= ...`` with ``SET search_path =
    public, pg_catalog`` turned an unqualified ``<=`` of the guard into the
    node's, so the guard sent every row whole. Every operator the door
    writes is therefore qualified, as its functions and types are. The
    ``OPERATOR()`` form has the generic precedence of any other operator,
    so the callers parenthesise wherever order matters.
    """
    return f'OPERATOR(pg_catalog.{symbol})'


def _text_of(value: str) -> str:
    """
    A column's text as the wire carries it, for its size: ``pg_catalog.format('%s', value)``.

    The guards measured each column as ``value::text``. For a type the node
    owns (a composite, an enum), that cast is a ``pg_cast`` entry the node
    may create (``CREATE CAST (s.c AS text) WITH FUNCTION s.tiny(s.c)``),
    which PostgreSQL picks before the automatic I/O cast, while the wire
    still carries the type's output function: a value measured as '' went
    whole. ``format('%s', v)`` always calls the type's OUTPUT function
    (record_out, enum_out, array_out, or a base type's, which only C can
    define), the text the wire carries; NULL is '' and counts 0, as before.
    """
    return f"pg_catalog.format('%s', {value})"


def cumulative_guard(source: str, max_bytes: int, suffix: str) -> str:
    """
    A SELECT of ``source``'s rows that the server stops sending once their running size passes ``max_bytes``.

    ::

        SELECT * FROM (SELECT rr_q.*, <size> AS rr_row_<s>,
                              sum(<size>) OVER (ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS rr_total_<s>
                         FROM <source> AS rr_q) AS rr_g
         WHERE rr_g.rr_total_<s> - rr_g.rr_row_<s> <= <max_bytes>

    A row is sent while the rows BEFORE it stay within the cap: the row that
    passes it is sent (its running size says so, and the reader refuses it
    as it reads it), and nothing after it. That one row is the remaining
    bound, as the cap's own crossing row is everywhere. For a whole result
    that must fit the cap (a read, execute, RETURNING).

    Args:
        source: A FROM item: a parenthesised query or a CTE's name.
        max_bytes: The cap.
        suffix: The guard columns' suffix (:func:`guard_suffix`).

    Returns:
        The SELECT, its two guard columns last.
    """
    size, row, total = _row_size(), f'{GUARD_ROW}{suffix}', f'{GUARD_TOTAL}{suffix}'
    return (
        f'SELECT * FROM (SELECT {GUARD_ALIAS}.*, {size} AS {row}, pg_catalog.sum({size}) OVER (ROWS BETWEEN '
        f'UNBOUNDED PRECEDING AND CURRENT ROW) AS {total} FROM {source} AS {GUARD_ALIAS}) AS rr_g WHERE '
        f'(rr_g.{total} {_op("-")} rr_g.{row}) {_op("<=")} {int(max_bytes)}'
    )


def describe_statement(statement: Statement) -> Statement:
    """
    ``SELECT * FROM (<query>) AS rr_q LIMIT 0``: the query's columns (names, count, types) and no row.

    ``LIMIT 0`` asks the query's plan for no row, so nothing of it runs
    (no function in it is called, no row is read or locked).
    """
    return _parse(f'SELECT * FROM ({statement.text}) AS {GUARD_ALIAS} LIMIT 0', statement.dialect)


#: The prefix of the guard's own name for each of the query's columns, by position (``rr_1_<s>``, ``rr_2_<s>``).
GUARD_COLUMN = 'rr_'

#: The prefix of the guard's flag: the row's values passed the cap and were sent NULL.
GUARD_OVER = 'rr_over_'


def guard_columns(count: int, suffix: str) -> List[str]:
    """The guard's names for a query's ``count`` columns, by position: ``rr_1_<s>`` ... ``rr_<count>_<s>``."""
    return [f'{GUARD_COLUMN}{position}_{suffix}' for position in range(1, count + 1)]


def null_guard(
    source: str, count: int, *, cap: int, suffix: str, ahead: Optional[int] = None, near: Optional[int] = None
) -> str:
    """
    A SELECT of ``source``'s rows whose over-cap values never go on the wire: sent NULL, the flag last.

    The query's ``count`` columns are renamed by position (``AS
    rr_q(rr_1_<s>, ...)``, so duplicate and unnamed columns are read as
    well), each row's size is its values' text lengths, computed ONCE per row
    in the innermost subquery (``OFFSET 0`` keeps the planner from pulling it
    up into the next level, where each use would compute it again), and each
    value goes out through one ``CASE`` on that size, its type kept::

        cumulative (ahead None): the running size of the rows up to this one
        SELECT CASE WHEN rr_total_<s> <= <cap> THEN rr_run_<s>.rr_1_<s> END AS rr_1_<s>, ...,
               rr_total_<s> > <cap> AS rr_over_<s>
          FROM (SELECT rr_sized_<s>.*, sum(rr_row_<s>) OVER (ROWS BETWEEN UNBOUNDED PRECEDING
                                                              AND CURRENT ROW) AS rr_total_<s>
                  FROM (<inner>) AS rr_sized_<s>) AS rr_run_<s>

        paging (ahead K, near M): the row's own size, and the sizes of the K, and the M, rows after it
        SELECT CASE WHEN rr_row_<s> <= <cap> THEN rr_sized_<s>.rr_1_<s> END AS rr_1_<s>, ...,
               rr_row_<s> > <cap> AS rr_over_<s>,
               COALESCE(sum(rr_row_<s>) OVER (ROWS BETWEEN 1 FOLLOWING AND K FOLLOWING), 0) AS rr_ahead_<s>,
               COALESCE(sum(rr_row_<s>) OVER (ROWS BETWEEN 1 FOLLOWING AND M FOLLOWING), 0) AS rr_near_<s>
          FROM (<inner>) AS rr_sized_<s>

    The lookahead is a SUM over a sliding frame, not a max: ``sum`` has an
    inverse transition, so PostgreSQL slides the frame in constant time per
    row (a ``max`` frame is recomputed for each row: about K times the work).
    The next FETCH of k rows, k no more
    than K (or M), holds no more than that frame's sum.

        <inner> = SELECT rr_q.rr_1_<s>, ..., COALESCE(octet_length(format('%s', rr_q.rr_1_<s>))::int8, 0) + ...
                         AS rr_row_<s>
                    FROM <source> AS rr_q(rr_1_<s>, ...) OFFSET 0

    Cumulative, for a result that must fit the cap (a read, execute's
    query): every row from the one whose running size passes the cap on is
    sent as NULLs with the flag true, and the reader stops at the first
    flagged row (no WHERE: a FETCH never waits on rows the server would
    skip to the end). Paging, for a result read page by page (the door's
    cursor, a node's own): a row alone over the cap is sent as NULLs with
    the flag, and the next FETCH is sized from the lookahead. No wrapper
    sorts: a window with neither PARTITION BY nor ORDER BY, a CASE and
    ``OFFSET 0`` pass rows through in the order the query gave them.

    Args:
        source: A parenthesised query.
        count: Its columns (from :func:`describe_statement`), at least one.
        cap: The bytes of values a result (cumulative) or a row (paging) may hold.
        suffix: The internal names' suffix (:func:`guard_suffix`).
        ahead: The paging guard's lookahead (K rows), or None for the cumulative guard.
        near: The paging guard's near lookahead (M rows, fewer than K).

    Returns:
        The SELECT: the query's columns, renamed, then the flag (and the lookahead).
    """
    names = guard_columns(count, suffix)
    sized, run = f'rr_sized_{suffix}', f'rr_run_{suffix}'
    row, total, over = f'{GUARD_ROW}{suffix}', f'{GUARD_TOTAL}{suffix}', f'{GUARD_OVER}{suffix}'
    size = f' {_op("+")} '.join(
        f'COALESCE(pg_catalog.octet_length({_text_of(f"{GUARD_ALIAS}.{name}")})::pg_catalog.int8, 0)' for name in names
    )
    picked = ', '.join(f'{GUARD_ALIAS}.{name}' for name in names)
    inner = f'SELECT {picked}, ({size}) AS {row} FROM {source} AS {GUARD_ALIAS}({", ".join(names)}) OFFSET 0'
    le, gt = _op('<='), _op('>')
    if ahead is not None:
        values = ', '.join(f'CASE WHEN {row} {le} {int(cap)} THEN {sized}.{name} END AS {name}' for name in names)
        following = f'COALESCE(pg_catalog.sum({row}) OVER (ROWS BETWEEN 1 FOLLOWING AND {{}} FOLLOWING), 0)'
        return (
            f'SELECT {values}, ({row} {gt} {int(cap)}) AS {over}, {following.format(int(ahead))} AS '
            f'{GUARD_AHEAD}{suffix}, '
            f'{following.format(near_rows(int(ahead)) if near is None else int(near))} AS {GUARD_NEAR}{suffix} '
            f'FROM ({inner}) AS {sized}'
        )
    values = ', '.join(f'CASE WHEN {total} {le} {int(cap)} THEN {run}.{name} END AS {name}' for name in names)
    return (
        f'SELECT {values}, ({total} {gt} {int(cap)}) AS {over} FROM (SELECT {sized}.*, pg_catalog.sum({row}) OVER '
        f'(ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS {total} FROM ({inner}) AS {sized}) AS {run}'
    )


def guarded_query(statement: Statement, count: int, *, cap: int, suffix: str, ahead: Optional[int] = None) -> Statement:
    """
    A query read through a server-side cursor under :func:`null_guard`: cumulative, or paging with ``ahead``.

    Args:
        statement: The query (:data:`ROWS_CURSOR`).
        count: Its columns, by :func:`describe_statement`.
        cap: The cap.
        suffix: The internal names' suffix.
        ahead: The paging guard's lookahead, or None.

    Returns:
        The wrapped statement; its placeholders are kept for :func:`driver_sql`.
    """
    return _parse(null_guard(f'({statement.text})', count, cap=cap, suffix=suffix, ahead=ahead), statement.dialect)


def chunk_guard(source: str, count: int, *, cap: int, chunk: int, suffix: str, padded: Iterable[int] = ()) -> str:
    """
    A SELECT of ``source``'s rows in which every row on the wire is bounded, with nothing buffered ahead.

    For a result read page by page with no cap on its total (the door's own
    cursor, a node's DECLARE). Each source row is sent as:

    - its values, as they are, when its size is at most ``chunk`` bytes;
    - NULLs and the flag, when its size passes ``cap`` (it can never be sent);
    - otherwise, ceil(n / ``chunk``) rows of parts: its columns' texts (each
      the type's output, as the wire would carry it), as UTF-8 bytes one
      after another, cut every ``chunk`` bytes (so a character or an escape
      cut in two is joined again exactly), each part base64; the first part
      carries the part count and each column's byte length (-1 for NULL, so
      NULL, ``''`` and an empty row stay apart). Its values come NULL.

    ::

        SELECT CASE WHEN rr_part_<s> = 0 AND rr_row_<s> <= <cap> THEN rr_u_<s>.rr_1_<s> END AS rr_1_<s>, ...,
               rr_row_<s> > <cap> AS rr_over_<s>, rr_part_<s>,
               CASE WHEN rr_part_<s> = 1 THEN <parts> END AS rr_parts_<s>,
               CASE WHEN rr_part_<s> = 1 THEN rr_lens_<s> END AS rr_lens_<s>,
               CASE WHEN rr_part_<s> > 0 THEN encode(substr(rr_bytes_<s>, (rr_part_<s> - 1) * <chunk> + 1,
                                                            <chunk>), 'base64') END AS rr_chunk_<s>,
               CASE WHEN rr_part_<s> = 0 THEN rr_row_<s> END AS rr_row_<s>
          FROM (SELECT rr_t_<s>.*, generate_series(<0 | 1>, <0 | parts>) AS rr_part_<s>
                  FROM (SELECT rr_s_<s>.*, CASE WHEN <chunk> < rr_row_<s> <= <cap> THEN
                                   convert_to(format('%s', rr_1_<s>), 'UTF8') || ... END AS rr_bytes_<s>,
                               CASE WHEN ... THEN ARRAY[<each length or -1>]::int8[] END AS rr_lens_<s>
                          FROM (SELECT rr_q.rr_1_<s>, ..., <size> AS rr_row_<s>
                                  FROM (SELECT * FROM <source> AS rr_q(rr_1_<s>, ...) OFFSET 0) AS rr_q
                                OFFSET 0) AS rr_s_<s>
                        OFFSET 0) AS rr_t_<s>) AS rr_u_<s>

    What PostgreSQL holds for the guard: the current source row and, for a
    chunked row, its text as bytes (about twice the row). No WindowAgg, Sort
    or Material: the subqueries are SubqueryScans and Limits (``OFFSET 0``)
    that pass rows through, and the set-returning function in the target
    list is a ProjectSet, which holds its one input row while it returns the
    row's parts. So the first FETCH waits for one source row, and the guard
    buffers nothing ahead. A FETCH's own result is another matter: PostgreSQL
    runs FETCH as a utility statement and keeps its whole result in the
    portal's store under work_mem, spilling past it; the database door sizes
    each FETCH to stay under work_mem. A whole row also
    carries its size (``rr_row_<s>``, NULL on a part), the reader's measure
    for that sizing. Each ``OFFSET 0`` keeps its level from being pulled up into
    the next: the node's query is evaluated once per source row (a volatile
    function in it once), the size once, the text once. Built-in functions
    only (octet_length, format, convert_to, num_nulls, generate_series,
    substr, encode): no object is created, so a role with SELECT alone, a
    read-only transaction and a hot standby all run it.

    The size is each column's ``octet_length(format('%s', value))``: its
    output function's text, which no node can replace (:func:`_text_of`);
    a bpchar's own octet_length, padding included, for the ``padded``
    positions, 0-based. As the null guard measures it.

    Args:
        source: A parenthesised query.
        count: Its columns (from :func:`describe_statement`), at least one.
        cap: The bytes a row may hold.
        chunk: The bytes of a part, and the largest row sent whole.
        suffix: The internal names' suffix (:func:`guard_suffix`).
        padded: The positions of bpchar columns.

    Returns:
        The SELECT: the query's columns, renamed, then the flag, the part, the parts, the lengths, the chunk and the
        size (:func:`chunk_columns`).
    """
    names = guard_columns(count, suffix)
    marked = set(padded)
    row, over = f'{GUARD_ROW}{suffix}', f'{GUARD_OVER}{suffix}'
    part, parts, lens = f'{GUARD_PART}{suffix}', f'{GUARD_PARTS}{suffix}', f'{GUARD_LENS}{suffix}'
    data, text = f'{GUARD_CHUNK}{suffix}', f'{GUARD_BYTES}{suffix}'
    sized, held, spread = f'rr_s_{suffix}', f'rr_t_{suffix}', f'rr_u_{suffix}'
    chunk, cap = int(chunk), int(cap)
    # Level 1: the node's query once a row (OFFSET 0), then each row's size once
    # Every operator in pg_catalog (_op); the OPERATOR() form's generic precedence is parenthesised away
    plus, minus, times, div = _op('+'), _op('-'), _op('*'), _op('/')
    eq, gt, le, cat = _op('='), _op('>'), _op('<='), _op('||')
    size = f' {plus} '.join(
        f'COALESCE(pg_catalog.octet_length('
        f'{f"{GUARD_ALIAS}.{name}" if position in marked else _text_of(f"{GUARD_ALIAS}.{name}")})'
        f'::pg_catalog.int8, 0)'
        for position, name in enumerate(names)
    )
    picked = ', '.join(f'{GUARD_ALIAS}.{name}' for name in names)
    once = f'(SELECT * FROM {source} AS {GUARD_ALIAS}({", ".join(names)}) OFFSET 0)'
    level1 = f'SELECT {picked}, ({size}) AS {row} FROM {once} AS {GUARD_ALIAS} OFFSET 0'
    # Level 2: a row between a chunk and the cap, as its columns' texts in UTF-8, and each one's length
    big = f'({sized}.{row} {gt} {chunk}) AND ({sized}.{row} {le} {cap})'
    texts = [f"pg_catalog.convert_to(pg_catalog.format('%s', {sized}.{name}), 'UTF8')" for name in names]
    lengths = ', '.join(
        f"CASE WHEN (pg_catalog.num_nulls({sized}.{name}) {eq} 1) THEN '-1'::pg_catalog.int8 "
        f'ELSE pg_catalog.octet_length({bytes_}) END'
        for name, bytes_ in zip(names, texts)
    )
    level2 = (
        f'SELECT {sized}.*, CASE WHEN {big} THEN ({f" {cat} ".join(texts)}) END AS {text}, CASE WHEN {big} THEN '
        f'ARRAY[{lengths}]::pg_catalog.int8[] END AS {lens} FROM ({level1}) AS {sized} OFFSET 0'
    )
    # Level 3: part 0 for a row sent whole (or flagged), parts 1 to n for a chunked one (a ProjectSet)
    count_parts = f'((pg_catalog.octet_length({held}.{text}) {plus} {chunk - 1}) {div} {chunk})'
    level3 = (
        f'SELECT {held}.*, pg_catalog.generate_series(CASE WHEN {held}.{text} IS NULL THEN 0 ELSE 1 END, '
        f'CASE WHEN {held}.{text} IS NULL THEN 0 ELSE {count_parts} END) AS {part} FROM ({level2}) AS {held}'
    )
    # Level 4: the values of a whole row, or the part's bytes
    values = ', '.join(
        f'CASE WHEN ({spread}.{part} {eq} 0) AND ({spread}.{row} {le} {cap}) THEN {spread}.{name} END AS {name}'
        for name in names
    )
    start = f'((({spread}.{part} {minus} 1) {times} {chunk}) {plus} 1)'
    piece = f'pg_catalog.substr({spread}.{text}, {start}, {chunk})'
    return (
        f'SELECT {values}, ({spread}.{row} {gt} {cap}) AS {over}, {spread}.{part} AS {part}, CASE WHEN '
        f'({spread}.{part} {eq} 1) THEN ((pg_catalog.octet_length({spread}.{text}) {plus} {chunk - 1}) {div} '
        f'{chunk}) END AS {parts}, CASE WHEN ({spread}.{part} {eq} 1) THEN {spread}.{lens} END AS {lens}, CASE WHEN '
        f"({spread}.{part} {gt} 0) THEN pg_catalog.encode({piece}, 'base64') END AS {data}, CASE WHEN "
        f'({spread}.{part} {eq} 0) THEN {spread}.{row} END AS {row} FROM ({level3}) AS {spread}'
    )


def chunk_columns(count: int, suffix: str) -> List[str]:
    """The columns a :func:`chunk_guard` result has: the query's renamed ones, then the guard's six."""
    return guard_columns(count, suffix) + [
        f'{prefix}{suffix}' for prefix in (GUARD_OVER, GUARD_PART, GUARD_PARTS, GUARD_LENS, GUARD_CHUNK, GUARD_ROW)
    ]


def chunked_query(
    statement: Statement, count: int, *, cap: int, chunk: int, suffix: str, padded: Iterable[int] = ()
) -> Statement:
    """A query read page by page through a server-side cursor under :func:`chunk_guard` (the door's own cursor)."""
    guarded = chunk_guard(f'({statement.text})', count, cap=cap, chunk=chunk, suffix=suffix, padded=padded)
    return _parse(guarded, statement.dialect)


@dataclass(frozen=True)
class DeclarePlan:
    """
    A node's ``DECLARE name [options] CURSOR [WITH | WITHOUT HOLD] FOR <query>``, as the door reads it.

    Attributes:
        cursor: The cursor's name as PostgreSQL keys it (a word folded to lower case, a quoted name as written).
        hold: Whether it is WITH HOLD (it outlives its transaction).
        query: The index of the query's first token.
        locking: Whether the query ends in FOR UPDATE, FOR NO KEY UPDATE, FOR SHARE or FOR KEY SHARE at its top
            level: such a cursor is left unwrapped, so UPDATE ... WHERE CURRENT OF keeps working on it.
        scroll: SCROLL (True), NO SCROLL (False), or neither (None).
        keyword: The index of the CURSOR keyword.
        updatable: Whether the query may be simply updatable (:func:`_simply_updatable`): such a cursor is
            left unwrapped as well, since UPDATE ... WHERE CURRENT OF works on it without FOR UPDATE.
    """

    cursor: str
    hold: bool
    query: int
    locking: bool
    scroll: Optional[bool] = None
    keyword: int = 0
    updatable: bool = False
    binary: bool = False

    @property
    def wrapped(self) -> bool:
        """
        Whether the door gives the query the chunk guard (:func:`chunk_guard`).

        Not a cursor that locks rows or may be simply updatable (WHERE CURRENT
        OF), not a BINARY one (the guard measures values as text, and a binary
        array can be several times that on the wire), and not a SCROLL one (a
        backward fetch would move over a chunked row's parts): each of those
        is sent as written and fetched one row at a time.
        """
        return not (self.locking or self.updatable or self.binary or self.scroll is True)


#: The words between DECLARE's name and CURSOR.
_DECLARE_OPTIONS: FrozenSet[str] = frozenset({'binary', 'asensitive', 'insensitive', 'no', 'scroll'})

#: Top-level words that make a SELECT no simply updatable scan of one table (PostgreSQL, DECLARE and WHERE CURRENT
#: OF): a join, grouping, a window, a set operation, LATERAL (not LIMIT, OFFSET or FETCH FIRST: PostgreSQL's search for
#: the cursor's position steps through a Limit node). Each is reserved in PostgreSQL's grammar, so no unquoted name is one.
_NOT_UPDATABLE_WORDS: FrozenSet[str] = frozenset(
    {'join', 'group', 'having', 'window', 'union', 'intersect', 'except', 'lateral'}
)

#: Built-in aggregates: one called at the query's top level makes it an aggregate query, never updatable.
_AGGREGATES: FrozenSet[str] = frozenset(
    {
        'count',
        'sum',
        'avg',
        'min',
        'max',
        'array_agg',
        'string_agg',
        'json_agg',
        'jsonb_agg',
        'json_object_agg',
        'jsonb_object_agg',
        'xmlagg',
        'bool_and',
        'bool_or',
        'every',
        'bit_and',
        'bit_or',
        'bit_xor',
        'stddev',
        'stddev_pop',
        'stddev_samp',
        'variance',
        'var_pop',
        'var_samp',
        'percentile_cont',
        'percentile_disc',
        'mode',
    }
)

#: The words that end a SELECT's FROM clause.
_AFTER_FROM: FrozenSet[str] = frozenset(
    {'where', 'group', 'having', 'window', 'order', 'limit', 'offset', 'fetch', 'for', 'union', 'intersect', 'except'}
)


def _simply_updatable(statement: Statement, query: int) -> bool:
    """
    Whether a cursor's query MAY be simply updatable, so ``UPDATE ... WHERE CURRENT OF`` works on it.

    PostgreSQL's rule: a SELECT from one table (or a simple view on one),
    with no join, GROUP BY, HAVING, DISTINCT, window, aggregate or set
    operation in the outer query (a LIMIT or OFFSET is stepped through), no subquery or function
    in FROM, and no WITH. Read from the tokens at the query's top level,
    CONSERVATIVELY: only a marker that rules it out answers False (and the
    cursor is wrapped); a query the reader cannot place answers True (left
    as written and fetched one row at a time, which loses nothing).

    Args:
        statement: The DECLARE.
        query: The index of its query's first token.
    """
    first = statement.word(query)
    # Step 1: a WITH, VALUES or a parenthesised query is never a simply updatable scan; TABLE t is one table
    if first in ('with', 'values') or statement.punct(query) == '(':
        return False
    if first != 'select':
        return True
    has_from = in_from = False
    for index in _top_level(statement, query + 1):
        word, previous = statement.word(index), statement.word(index - 1)
        # Step 2: the markers that rule it out, wherever they stand at the top level
        if word in _NOT_UPDATABLE_WORDS:
            return False
        if word == 'distinct' and previous == 'select':
            return False
        if word == 'over' and statement.punct(index - 1) == ')':
            return False
        if word in _AGGREGATES and statement.punct(index + 1) == '(':
            return False
        # Step 3: FROM (not IS DISTINCT FROM): one relation, not a subquery, a function or a list
        if word == 'from' and previous != 'distinct':
            has_from = in_from = True
            name = index + 1 + (1 if statement.word(index + 1) == 'only' else 0)
            if statement.punct(name) == '(':
                return False
            while statement.punct(name + 1) == '.' and statement.kind(name + 2) in (WORD, QUOTED):
                name += 2
            if statement.punct(name + 1) == '(':
                return False
        elif word in _AFTER_FROM:
            in_from = False
        elif in_from and statement.punct(index) == ',':
            return False
    # Step 4: a SELECT with no FROM reads no table
    return has_from


def declare_plan(statement: Statement) -> Optional[DeclarePlan]:
    """
    Read a node's DECLARE; None when it is not one of the shape PostgreSQL's grammar gives it.

    Args:
        statement: A statement whose first keyword is DECLARE.
    """
    if statement.word(0) != 'declare' or statement.kind(1) not in (WORD, QUOTED):
        return None
    index = 2
    scroll: Optional[bool] = None
    binary = False
    while statement.word(index) in _DECLARE_OPTIONS:
        if statement.word(index) == 'scroll':
            scroll = statement.word(index - 1) != 'no'
        binary = binary or statement.word(index) == 'binary'
        index += 1
    if statement.word(index) != 'cursor':
        return None
    keyword = index
    index += 1
    hold = False
    if statement.word(index) in ('with', 'without') and statement.word(index + 1) == 'hold':
        hold, index = statement.word(index) == 'with', index + 2
    if statement.word(index) != 'for' or index + 1 >= len(statement):
        return None
    query = index + 1
    words = [statement.word(position) for position in _top_level(statement, query)]
    locking = any(
        words[position] == 'for' and words[position + 1 : position + 2] in (['update'], ['share'], ['no'], ['key'])
        for position in range(len(words) - 1)
    )
    return DeclarePlan(
        cursor=statement.name(1),
        hold=hold,
        query=query,
        locking=locking,
        scroll=scroll,
        keyword=keyword,
        updatable=_simply_updatable(statement, query),
        binary=binary,
    )


def declare_query(statement: Statement, plan: DeclarePlan) -> Statement:
    """A node's DECLARE's query alone, to describe (:func:`describe_statement`)."""
    return _parse(statement.text[statement.span(plan.query)[0] :], statement.dialect)


def declare_statement(
    statement: Statement,
    plan: DeclarePlan,
    count: int,
    *,
    cap: int,
    chunk: int,
    suffix: str,
    padded: Iterable[int] = (),
) -> Statement:
    """
    A node's DECLARE with its query under :func:`chunk_guard`, declared NO SCROLL: the cursor's rows carry it.

    A cursor declared with neither SCROLL nor NO SCROLL is declared NO
    SCROLL here: the database door builds this form for it only once
    PostgreSQL has made the cursor as written NO SCROLL (its plan cannot scan
    backward), so the semantics are PostgreSQL's own; it reads it forward in
    logical rows (a chunked row's parts are one row). A SCROLL one is never
    wrapped (:attr:`DeclarePlan.wrapped`).

    Args:
        statement: The DECLARE.
        plan: Its plan (:func:`declare_plan`), :attr:`DeclarePlan.wrapped`.
        count: The query's columns, by :func:`describe_statement`.
        cap: The bytes one row may hold.
        chunk: The bytes of a part, and the largest row sent whole.
        suffix: The internal names' suffix.
        padded: The positions of its bpchar columns.
    """
    start, keyword = statement.span(plan.query)[0], statement.span(plan.keyword)[0]
    head = statement.text[:keyword] + ('NO SCROLL ' if plan.scroll is None else '') + statement.text[keyword:start]
    guarded = chunk_guard(f'({statement.text[start:]})', count, cap=cap, chunk=chunk, suffix=suffix, padded=padded)
    return _parse(f'{head}{guarded}', statement.dialect)


@dataclass(frozen=True)
class FetchPlan:
    """
    A node's ``FETCH [direction] [FROM | IN] cursor``, as the door reads it.

    Attributes:
        cursor: The cursor's name as PostgreSQL keys it; ``''`` when the last token names none.
        rows: The rows a count or ALL asks for (ALL: None), or 1 for a direction that moves one row.
        one_row: A direction that moves one row (NEXT, PRIOR, FIRST, LAST, ABSOLUTE, RELATIVE, a bare FORWARD or
            BACKWARD, none at all): sent as it is.
        forward: The direction of a count or ALL (a sign flips it).
        tail: The text after the count or ALL (FROM or IN and the cursor's name), verbatim.
    """

    cursor: str
    rows: Optional[int]
    one_row: bool
    forward: bool
    tail: str


def fetch_plan(statement: Statement) -> FetchPlan:
    """
    Read a node's FETCH.

    Raises:
        StatementError: A count that is no whole number.
    """
    cursor = statement.name(len(statement) - 1) if len(statement) > 1 else ''
    index, forward = 1, True
    direction = statement.word(index)
    if direction in _FETCH_ONE_ROW:
        return FetchPlan(cursor, 1, True, True, '')
    if direction in ('forward', 'backward'):
        forward, index = direction == 'forward', index + 1
    sign = statement.punct(index)
    if sign in ('+', '-') and statement.kind(index + 1) == NUMBER:
        index += 1
        forward = forward if sign == '+' else not forward
    if statement.kind(index) == NUMBER:
        rows: Optional[int] = abs(_fetch_count(statement, index))
    elif statement.word(index) == 'all':
        rows = None
    else:
        return FetchPlan(cursor, 1, True, forward, '')
    # A count of 0 fetches the current row again: one row
    if rows == 0:
        return FetchPlan(cursor, 1, True, forward, '')
    tail = statement.text[statement.span(index + 1)[0] :] if index + 1 < len(statement) else ''
    return FetchPlan(cursor, rows, False, forward, tail)


def fetch_text(plan: FetchPlan, rows: int, *, forward: Optional[bool] = None) -> str:
    """``FETCH FORWARD|BACKWARD <rows> <tail>``: one batch of a node's FETCH, from the same cursor."""
    way = plan.forward if forward is None else forward
    text = f'FETCH {"FORWARD" if way else "BACKWARD"} {int(rows)}'
    return f'{text} {plan.tail}' if plan.tail else text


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
    A :data:`ROWS_FETCH` statement held to ``limit`` rows: a FETCH from a cursor the node declared.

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


# ==== A transaction's modes ====================================================

#: The isolation levels PostgreSQL takes, by their words (READ UNCOMMITTED runs as READ COMMITTED there).
ISOLATION_LEVELS: Dict[Tuple[str, ...], str] = {
    ('serializable',): 'serializable',
    ('repeatable', 'read'): 'repeatable read',
    ('read', 'committed'): 'read committed',
    ('read', 'uncommitted'): 'read uncommitted',
}


@dataclass(frozen=True)
class TransactionModes:
    """
    What a transaction's opening sets of its own mode: PostgreSQL's ``SET TRANSACTION`` modes.

    Each is None when not named (the database's default: the role's
    default_transaction_isolation, and the door's read-write).

    Attributes:
        isolation: One of :data:`ISOLATION_LEVELS`' values.
        read_only: READ ONLY (True) or READ WRITE (False).
        deferrable: DEFERRABLE (True) or NOT DEFERRABLE (False); PostgreSQL acts on it only for a SERIALIZABLE
            READ ONLY transaction.
    """

    isolation: Optional[str] = None
    read_only: Optional[bool] = None
    deferrable: Optional[bool] = None

    def __bool__(self) -> bool:
        """Whether any mode is named."""
        return self.isolation is not None or self.read_only is not None or self.deferrable is not None

    def merged(self, later: 'TransactionModes') -> 'TransactionModes':
        """These modes with each one ``later`` names put over them, as a second SET TRANSACTION does."""
        return TransactionModes(
            later.isolation if later.isolation is not None else self.isolation,
            later.read_only if later.read_only is not None else self.read_only,
            later.deferrable if later.deferrable is not None else self.deferrable,
        )

    def sql(self) -> str:
        """``SET TRANSACTION`` of the named modes, in PostgreSQL's words; ``''`` when none is named."""
        parts = []
        if self.isolation is not None:
            parts.append(f'ISOLATION LEVEL {self.isolation.upper()}')
        if self.read_only is not None:
            parts.append('READ ONLY' if self.read_only else 'READ WRITE')
        if self.deferrable is not None:
            parts.append('DEFERRABLE' if self.deferrable else 'NOT DEFERRABLE')
        return f'SET TRANSACTION {", ".join(parts)}' if parts else ''


def isolation_level(value: Any) -> Optional[str]:
    """
    An isolation level as a call names it: ``read committed``, ``repeatable read``, ``serializable`` or ``read uncommitted``.

    Case, ``_`` and ``-`` for the space are free (``REPEATABLE_READ``).

    Args:
        value: The argument; None names none.

    Returns:
        The level in PostgreSQL's words, or None.

    Raises:
        ValueError: Not a string, or no level PostgreSQL has, in words naming the levels.
    """
    if value is None:
        return None
    words = tuple(re.sub(r'[\s_\-]+', ' ', value).strip().lower().split(' ')) if isinstance(value, str) else ()
    level = ISOLATION_LEVELS.get(words)
    if level is None:
        raise ValueError(
            '"isolation" must be one of read committed, repeatable read, serializable (or read uncommitted, which '
            'PostgreSQL runs as read committed)'
        )
    return level


def _transaction_mode_list(statement: Statement, index: int) -> TransactionModes:
    """
    PostgreSQL's transaction_mode_list from ``index`` to the statement's end: modes apart by ``,`` or a space.

    Raises:
        StatementError: Anything that is no mode PostgreSQL's grammar takes, in words naming the modes.
    """
    modes = TransactionModes()
    end = len(statement)
    while index < end:
        word = statement.word(index)
        if word == 'isolation' and statement.word(index + 1) == 'level':
            for words, level in ISOLATION_LEVELS.items():
                if tuple(statement.word(index + 2 + k) for k in range(len(words))) == words:
                    modes = modes.merged(TransactionModes(isolation=level))
                    index += 2 + len(words)
                    break
            else:
                raise StatementError(_MODES_WORDS)
        elif word == 'read' and statement.word(index + 1) in ('only', 'write'):
            modes = modes.merged(TransactionModes(read_only=statement.word(index + 1) == 'only'))
            index += 2
        elif word == 'deferrable':
            modes = modes.merged(TransactionModes(deferrable=True))
            index += 1
        elif word == 'not' and statement.word(index + 1) == 'deferrable':
            modes = modes.merged(TransactionModes(deferrable=False))
            index += 2
        else:
            raise StatementError(_MODES_WORDS)
        if index < end and statement.punct(index) == ',':
            index += 1
            if index == end:
                raise StatementError(_MODES_WORDS)
    return modes


#: The words of a transaction mode the door cannot read.
_MODES_WORDS = (
    'A transaction mode is ISOLATION LEVEL (SERIALIZABLE, REPEATABLE READ, READ COMMITTED or READ UNCOMMITTED), '
    'READ ONLY, READ WRITE, DEFERRABLE or NOT DEFERRABLE, apart by commas; this one is none of them.'
)


def set_transaction_modes(statement: Statement) -> Optional[TransactionModes]:
    """
    The modes of a ``SET TRANSACTION <modes>``, which the database door takes as its transaction's opening.

    ``SET TRANSACTION SNAPSHOT`` and ``SET SESSION CHARACTERISTICS AS
    TRANSACTION`` are no such statement (None: the rules refuse them).

    Args:
        statement: The call's one statement.

    Returns:
        The modes, or None when the statement is no SET TRANSACTION of modes.

    Raises:
        StatementError: SET TRANSACTION followed by no mode the grammar takes.
    """
    if statement.words(2) != ('set', 'transaction') or statement.word(2) == 'snapshot':
        return None
    modes = _transaction_mode_list(statement, 2)
    if not modes:
        raise StatementError(_MODES_WORDS)
    return modes


def begin_modes(statement: Statement) -> Optional[TransactionModes]:
    """
    The modes of ``BEGIN [WORK | TRANSACTION] <modes>`` or ``START TRANSACTION <modes>``: the door's begin with them.

    A bare BEGIN is :func:`transaction_verb`'s (None here); ``BEGIN
    IMMEDIATE``, ``EXCLUSIVE`` and ``DEFERRED`` (SQLite's) are no modes and
    stay refused.

    Args:
        statement: The call's one statement.

    Returns:
        The modes, or None when the statement is no BEGIN or START TRANSACTION naming any.

    Raises:
        StatementError: Such a statement followed by no mode the grammar takes.
    """
    words = statement.words(2)
    if words[:1] == ('begin',):
        index = 2 if words[1:2] in (('work',), ('transaction',)) else 1
    elif words == ('start', 'transaction'):
        index = 2
    else:
        return None
    if index >= len(statement) or statement.word(index) in ('immediate', 'exclusive', 'deferred'):
        return None
    return _transaction_mode_list(statement, index)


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


#: ALTER ROLE, USER, DATABASE and SYSTEM: their SET and RESET change a setting's default for later sessions. The
#: account rule (:data:`_ACCOUNT_FORMS`) refuses the first three in every form before this is asked, so only SYSTEM
#: reaches it; the others stay as a second line.
_ALTER_DEFAULTS: FrozenSet[str] = frozenset({'role', 'user', 'database', 'system'})


#: The statements that change the tenant's account, refused in every form on the door's shared server:
#: ALTER ROLE, ALTER USER and ALTER GROUP (its alias), ALTER DATABASE, and the two the tenant role can run
#: of its neighbours, DROP OWNED and REASSIGN OWNED. Verified as a hosted-shaped tenant role on PostgreSQL 18.3 (no
#: SUPERUSER, CREATEROLE or CREATEDB, owning no database, member of no role): it runs ALTER ROLE / USER ... SET,
#: RESET, IN DATABASE ... SET and PASSWORD on itself, DROP OWNED BY itself and REASSIGN OWNED BY itself TO itself;
#: the server refuses it ALTER ROLE's CONNECTION LIMIT, VALID UNTIL, attributes and RENAME, every ALTER DATABASE and
#: COMMENT ON DATABASE (not the owner), CREATE / DROP / ALTER of ROLE, USER and GROUP, GRANT and REVOKE of a role's
#: membership, REASSIGN to another role, ALTER DEFAULT PRIVILEGES FOR another role, COMMENT ON ROLE and SECURITY
#: LABEL (no provider loaded); ALTER SYSTEM and DROP DATABASE never run inside a transaction block, where every door
#: statement runs, and the role holds neither (no ALTER SYSTEM privilege, not the owner). Object GRANT and REVOKE,
#: and ALTER DEFAULT PRIVILEGES for its own objects, stay the node's.
_ACCOUNT_FORMS: Dict[Tuple[str, str], str] = {
    ('alter', 'role'): 'ALTER ROLE',
    ('alter', 'user'): 'ALTER USER',
    ('alter', 'group'): 'ALTER GROUP',
    ('alter', 'database'): 'ALTER DATABASE',
    ('drop', 'owned'): 'DROP OWNED',
    ('reassign', 'owned'): 'REASSIGN OWNED',
}


def _changes_account(statement: Statement) -> Optional[str]:
    """
    Whether the statement changes the tenant's account (:data:`_ACCOUNT_FORMS`); the refusal's words when it does.

    A role's or a database's default (``ALTER ROLE CURRENT_USER SET
    search_path ...``) is every later session's: another node's unqualified
    names shadowed, an idle or a lock timeout as a denial, row security
    switched; and PASSWORD (or, where the server allows them, CONNECTION
    LIMIT and VALID UNTIL) would keep every other caller out. On a
    PostgreSQL target no DO and no CREATE FUNCTION or PROCEDURE reaches the
    database (refuse_statement), so no body the rules do not read runs them.

    ``ALTER USER MAPPING FOR ...`` is no ALTER USER: it changes the options of
    the caller's mapping to a foreign server, not the account, and no rule
    of the door's refuses it. PostgreSQL reads it so only with FOR after
    MAPPING; ``ALTER USER mapping SET ...`` alters a role
    named mapping, and is refused.

    Args:
        statement: The call's one statement.

    Returns:
        The words, or None.
    """
    if statement.words(4) == ('alter', 'user', 'mapping', 'for'):
        return None
    form = _ACCOUNT_FORMS.get(tuple(statement.words(2)))
    if form is None:
        return None
    return f"{form} changes the tenant's account for every later session; the database's owner does that, not a node."


def _alters_bound_default(statement: Statement) -> Optional[str]:
    """
    Whether ALTER ROLE / USER / DATABASE / SYSTEM ... SET or RESET changes a bound setting's default; its words.

    The setting is the name after the top-level SET or RESET (dotted: a
    custom setting, never a bound); ``RESET ALL`` resets them all, and is
    refused too. ``SET TABLESPACE`` and the like name no bound setting.
    """
    for index in _top_level(statement, 2):
        word = statement.word(index)
        if word not in ('set', 'reset'):
            continue
        if word == 'reset' and statement.word(index + 1) == 'all':
            return 'ALTER ... RESET ALL resets the defaults of the settings that bound this door.'
        name = statement.name(index + 1).translate(_ASCII_LOWER)
        if name in BOUND_SETTINGS and statement.punct(index + 2) != '.':
            return f"ALTER {statement.word(1).upper()} ... {word.upper()} {name} changes the door's bounds."
    return None


#: The memory settings, refused in the words that say whose they are.
_MEMORY_SETTINGS: FrozenSet[str] = frozenset(
    {'work_mem', 'hash_mem_multiplier', 'maintenance_work_mem', 'temp_buffers', 'logical_decoding_work_mem'}
)


def _memory_words(form: str, name: str) -> str:
    """The refusal of a change of a memory setting: the shared server's to set, never a node's."""
    return (
        f"{form} of {name} is the shared database server's to set: what one operation may take of its "
        'memory stays at the database default for every caller, since the server is shared.'
    )


#: What ``CREATE [OR REPLACE]`` and ``ALTER`` may name whose SET clause holds while the routine runs.
_ROUTINE_WORDS: Dict[str, FrozenSet[str]] = {
    'create': frozenset({'function', 'procedure'}),
    'alter': frozenset({'function', 'procedure', 'routine'}),
}


def _routine_sets_bound(statement: Statement) -> Optional[str]:
    """
    Whether a function's or procedure's own SET clause names a bound setting; its words when it does.

    ``CREATE FUNCTION big() ... SET work_mem = '1GB' AS '...'`` (and ``ALTER
    FUNCTION big() SET work_mem = '1GB'``) makes every call of it run under
    that value, past the door's bounds, for as long as the call runs: the
    body is a string, never read, so nothing else shows it. The SET clause is
    a top-level ``SET name`` after the routine's name (its arguments are
    inside parentheses); a dotted name is a custom setting. RESET, RESET ALL,
    SET SCHEMA and the SET of any other setting (``search_path`` above all)
    stay the node's.

    Args:
        statement: The call's one statement.

    Returns:
        The refusal's words, or None.
    """
    first = statement.first_keyword
    index = 1
    if first == 'create' and statement.words(3)[1:] == ('or', 'replace'):
        index = 3
    kinds = _ROUTINE_WORDS.get(first)
    if kinds is None or statement.word(index) not in kinds:
        return None
    form = f'{first.upper()} {statement.word(index).upper()} ... SET'
    for position in _top_level(statement, index + 1):
        if statement.word(position) != 'set':
            continue
        name = statement.name(position + 1).translate(_ASCII_LOWER)
        if name not in BOUND_SETTINGS or statement.punct(position + 2) == '.':
            continue
        if name in _MEMORY_SETTINGS:
            return _memory_words(form, name)
        return f"{form} {name} changes the door's bounds for every call of the routine."
    return None


#: The refusal of COPY ... TO STDOUT / FROM STDIN (no node ever ran it: psycopg2 refuses it on execute, on develop too).
CLIENT_COPY_REFUSAL = (
    'COPY to or from the client (TO STDOUT, FROM STDIN) is not available through the database door: the driver '
    'never ran it here. Read the rows with a query, and write them with INSERT.'
)


def _copies_with_the_client(statement: Statement) -> bool:
    """
    Whether a COPY copies to or from the client: ``TO STDOUT`` or ``FROM STDIN``, in any spelling.

    COPY's target follows its top-level ``TO`` or ``FROM`` (a ``(query)``
    and a column list are inside parentheses, so a ``TO`` or ``FROM`` there
    is the query's own). STDIN and STDOUT are keywords in COPY's grammar
    (``copy_file_name``: a string, STDIN or STDOUT), never a quoted name;
    the old ``COPY t TO STDOUT CSV`` form and the ``WITH (...)`` form name
    them the same way. COPY to or from a server file, or a PROGRAM, is the
    database's own permission (pg_read_server_files, pg_write_server_files,
    pg_execute_server_program), as before.

    Args:
        statement: The statement.

    Returns:
        True for a COPY to or from the client.
    """
    if statement.first_keyword != 'copy':
        return False
    for index in _top_level(statement, 1):
        word = statement.word(index)
        if word in ('to', 'from') and statement.word(index + 1) in ('stdout', 'stdin'):
            return True
    return False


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
    # Step 1a: the tenant's account itself, in every form
    account = _changes_account(statement)
    if account is not None:
        return account
    # Step 1b: the server's default of a bound setting is every later session's (a quoting mismatch:
    # standard_conforming_strings off by default makes psycopg2 quote for the other lexing)
    if first == 'alter' and statement.word(1) in _ALTER_DEFAULTS:
        return _alters_bound_default(statement)
    # Step 1c: a function's or procedure's own SET clause holds while it runs, past the door's bounds
    routine = _routine_sets_bound(statement)
    if routine is not None:
        return routine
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
    # Step 5: a setting in the door's bounds; the transaction's own modes have their one way in
    if name in _MEMORY_SETTINGS:
        return _memory_words(first.upper(), name)
    if name in ('transaction_isolation', 'transaction_read_only'):
        return (
            f"{first.upper()} of {name} changes the door's bounds: name the transaction's isolation and READ ONLY "
            "in begin's arguments, or send SET TRANSACTION ISOLATION LEVEL ... as its first statement."
        )
    if name in BOUND_SETTINGS:
        return f"{first.upper()} of {name} changes the door's bounds."
    return None


def _call_refusal(sql: str, tokens: Iterable[Tuple[int, int, int]], nested: bool) -> str:
    """
    The refusal's words for a call the rules refuse, read from a stream of tokens; ``''`` for none.

    A call is a name token (a word, folded to lower case, or a quoted
    identifier, case-sensitive, as PostgreSQL names functions), with or
    without ``pg_catalog.``, followed by ``(``: a session-level advisory lock
    (:data:`SESSION_ADVISORY_LOCKS`), or a function that runs a query given as
    text (:data:`QUERY_TEXT_FUNCTIONS`; ``ts_rewrite`` with two arguments,
    :data:`_QUERY_TEXT_BY_ARITY`), or set_config whose first argument is a
    bound setting or no plain literal at all. In a CREATE or ALTER, any of
    those functions named after ``=`` with no ``(`` (``SFUNC = set_config``,
    ``FINALFUNC = pg_catalog.pg_advisory_lock``) is refused too: the database
    calls it itself, with arguments no rule reads. The
    tokens are read once and never kept, so the wire text of
    :func:`one_wire_statement` is read in flat memory.

    Args:
        sql: The text the tokens' offsets are in.
        tokens: ``(kind code, start, end)`` in order, no ``;`` among them.
        nested: Whether block comments nest (a quoted name's UESCAPE is read with it).
    """
    previous: Optional[Tuple[int, int, int]] = None
    depth = 0
    # The calls whose refusal turns on their arity: name, the depth inside their parentheses, commas so far
    counting: List[List[Any]] = []
    # set_config( just read: 1 waits for its first argument, 2 for the comma that ends it
    config = 0
    # A CREATE or ALTER (None until the first token is read), where `key = name` may name a function the database
    # calls itself; where the tokens since the last `=` stand in `= name.name`: 1 a name may come (after `=` or
    # `.`), 2 a name just came, 0 neither; a refused function so named, judged at the next token: a `(` makes it a
    # call (the rules below), a `.` a schema, anything else a reference
    ddl: Optional[bool] = None
    assigned = 0
    referenced = ''
    for token in tokens:
        kind, start, end = token
        mark = sql[start:end] if kind == _U else ''
        # A refused function named with no call (SFUNC = set_config): the database calls it with arguments no rule
        # reads
        if referenced:
            if mark not in ('(', '.'):
                return _support_words(referenced)
            referenced = ''
        if ddl is None:
            ddl = kind == _W and _token_name(sql, token, nested) in ('create', 'alter')
        if mark == '=':
            assigned = 1
        elif kind in (_W, _Q) and assigned == 1:
            assigned = 2
            if ddl:
                named = _token_name(sql, token, nested)
                referenced = named if named in _CALLED_FUNCTIONS else ''
        elif kind == _S and assigned == 1 and ddl:
            # A support function named by a string literal (SFUNC = 'set_config', FUNCTION = 'pg_catalog.dblink'):
            # PostgreSQL reads it as the function's name, so it is judged as one. A string no plain literal (E'',
            # U&'', $$...$$) cannot be read here, so it is refused after = in a CREATE or ALTER
            assigned = 0
            literal = _plain_literal(sql, start, end)
            if literal is None:
                return _UNREAD_OPTION_WORDS
            named = literal.rsplit('.', 1)[-1].strip().strip('"').translate(_ASCII_LOWER)
            if named in _CALLED_FUNCTIONS:
                return _support_words(named)
        elif mark == '.' and assigned == 2:
            assigned = 1
        else:
            assigned = 0
        # set_config's first argument names the setting: a plain literal alone, and never a bound one
        if config == 1:
            setting = _plain_literal(sql, start, end) if kind == _S else None
            if setting is None:
                if SET_CONFIG_UNREAD_REFUSED:
                    return _SET_CONFIG_UNKNOWN
                config = 0
            elif setting.translate(_ASCII_LOWER) in BOUND_SETTINGS:
                return f"This door refuses set_config('{setting}', ...): it changes the door's bounds."
            else:
                config = 2
        elif config == 2:
            if mark != ',' and SET_CONFIG_UNREAD_REFUSED:
                return _SET_CONFIG_UNKNOWN
            config = 0
        if mark == '(':
            depth += 1
            if previous is not None and previous[0] in (_W, _Q):
                name = _token_name(sql, previous, nested)
                if name in SESSION_ADVISORY_LOCKS:
                    return (
                        f'This door refuses {name}(): a session-level advisory lock outlives the transaction. Use '
                        'the transaction-level form (pg_advisory_xact_lock and its kin), which ends with it.'
                    )
                if name in QUERY_TEXT_FUNCTIONS:
                    return _query_text_words(name)
                if name in _QUERY_TEXT_BY_ARITY:
                    counting.append([name, depth, 0])
                if name == 'set_config':
                    config = 1
        elif mark == ',' and counting and counting[-1][1] == depth:
            counting[-1][2] += 1
        elif mark == ')':
            if counting and counting[-1][1] == depth:
                name, _, commas = counting.pop()
                if commas + 1 == _QUERY_TEXT_BY_ARITY[name]:
                    return _query_text_words(name)
            depth -= 1
        previous = token
    return _support_words(referenced) if referenced else ''


#: Whether set_config whose first argument is not one plain string literal is refused on every path: its setting
#: could be a bound one the door cannot read (a standard_conforming_strings mismatch). A loss only for a dynamic
#: setting name; a later decision may reverse it: then False, and only a literal naming a bound setting is
#: refused (a dynamic name then reaches the server, where a bound one is still overridden by the door's SET LOCAL
#: pins in every transaction and refused at the connect if it outlives one).
SET_CONFIG_UNREAD_REFUSED = True

#: set_config whose setting the door cannot read: refused on every path, since its name could be a bound one.
_SET_CONFIG_UNKNOWN = (
    'This door refuses set_config() whose first argument is not one plain string literal (it names the setting; '
    "the door cannot tell it is none of its bounds): write the name as a literal, set_config('myapp.x', ...)."
)


def _plain_literal(sql: str, start: int, end: int) -> Optional[str]:
    """A plain ``'...'`` literal's value (``''`` made one quote); None for any other string form or a continued one."""
    if sql[start] != "'" or sql[end - 1] != "'":
        return None
    body = sql[start + 1 : end - 1]
    # A lone quote inside would mean a continued string ('a' newline 'b'): not one plain literal
    if "'" in body.replace("''", ''):
        return None
    return body.replace("''", "'")


def _token_name(sql: str, token: Tuple[int, int, int], nested: bool) -> str:
    """A word's text folded to lower case, or a quoted identifier's name."""
    kind, start, end = token
    if kind == _W:
        return sql[start:end].translate(_ASCII_LOWER)
    return _read_quoted(sql, start, nested)[1]


def _query_text_words(name: str) -> str:
    """The refusal of a function that runs a query given as text."""
    return (
        f"This door refuses {name}(): it runs a query given as text, which the door's rules never see; send the "
        'query itself.'
    )


#: The functions the call rules refuse, which a CREATE or ALTER may also name without calling them, as a function
#: the database calls itself (an aggregate's SFUNC, FINALFUNC, COMBINEFUNC, SERIALFUNC, DESERIALFUNC, MSFUNC,
#: MINVFUNC or MFINALFUNC, an operator's FUNCTION, RESTRICT or JOIN): set_config, the session-level advisory locks,
#: and the functions that run a query given as text.
_CALLED_FUNCTIONS: FrozenSet[str] = frozenset(
    {'set_config'} | SESSION_ADVISORY_LOCKS | QUERY_TEXT_FUNCTIONS | frozenset(_QUERY_TEXT_BY_ARITY)
)


#: The refusal of a string after ``=`` in a CREATE or ALTER that is no plain literal.
_UNREAD_OPTION_WORDS = (
    "This door refuses a value after = in a CREATE or ALTER written as E'...', U&'...' or a dollar-quoted string: "
    "write it as a plain '...' literal."
)


def _support_words(name: str) -> str:
    """The refusal of a refused function named as one the database calls itself (``SFUNC = set_config``)."""
    if name == 'set_config':
        why = "it changes a setting the door cannot read, which can be one of the door's bounds"
    elif name in SESSION_ADVISORY_LOCKS:
        why = 'a session-level advisory lock outlives the transaction'
    else:
        why = "it runs a query given as text, which the door's rules never see"
    return (
        f"This door refuses {name} named as a function the database calls itself (an aggregate's SFUNC, "
        "FINALFUNC or COMBINEFUNC, an operator's FUNCTION): the database calls it with arguments the door never "
        f'reads, and {why}.'
    )


#: The words between CREATE and TABLE of ``CREATE TABLE ... AS``: its persistence.
_TABLE_PERSISTENCE: FrozenSet[str] = frozenset({'global', 'local', 'temporary', 'temp', 'unlogged'})


def _executes_prepared(statement: Statement) -> bool:
    """
    Whether the statement runs a prepared statement: ``EXECUTE``, in the two forms PostgreSQL's grammar has for it.

    ``EXECUTE name``; that, or ``CREATE TABLE ... AS EXECUTE name``, behind
    ``EXPLAIN`` (``ANALYZE``, ``VERBOSE`` or an option list); and ``CREATE
    [GLOBAL | LOCAL] [TEMPORARY | TEMP | UNLOGGED] TABLE ... AS EXECUTE name``,
    read at the first top-level AS after TABLE (the column list and the WITH
    options are inside parentheses, so that AS is the one before the query;
    an ``AS execute`` alias inside a SELECT comes later). A PREPARE takes no
    EXECUTE, nor does a DECLARE.

    Args:
        statement: The call's one statement.

    Returns:
        True for a statement that runs a prepared statement.
    """
    index = 0
    # Step 1: past EXPLAIN and its options, to the statement it explains
    if statement.word(0) == 'explain':
        index = 1
        if statement.punct(1) == '(':
            close = _close_paren(statement, 1)
            if close is None:
                return False
            index = close + 1
        else:
            while statement.word(index) in ('analyze', 'analyse', 'verbose'):
                index += 1
    if statement.word(index) == 'execute':
        return True
    if statement.word(index) != 'create':
        return False
    # Step 2: CREATE [persistence] TABLE ..., and its first top-level AS
    table = False
    for position in _top_level(statement, index + 1):
        word = statement.word(position)
        if not table:
            if word == 'table':
                table = True
            elif word not in _TABLE_PERSISTENCE:
                return False
        elif word == 'as':
            return statement.word(position + 1) == 'execute'
    return False


#: The refusal of a statement whose body the door's rules cannot read, on a PostgreSQL target (every one is a
#: RocketRide-hosted database: targets.py), the same on every path.
UNREAD_BODY_REFUSAL = (
    'DO, CREATE FUNCTION and CREATE PROCEDURE are not available on RocketRide-hosted databases: the door cannot '
    'read the body they carry. Send the statements the body would run, one call each (begin, then commit, keeps '
    'them in one transaction).'
)

#: The refusal of an UPDATE of pg_settings, which PostgreSQL turns into set_config of whatever setting it names.
SETTINGS_UPDATE_REFUSAL = (
    'This door refuses an UPDATE of pg_settings, and anything made over it (a view, a rule): it changes settings the '
    'door cannot read. Read pg_settings as you like; change a setting of your own with SET name = value.'
)


def _carries_unread_body(statement: Statement) -> bool:
    """
    Whether the statement is DO, or creates a function or procedure: a body the rules never read.

    DO is the statement's first word (``DO [LANGUAGE x] body``; a rule's
    ``DO INSTEAD`` and ``ON CONFLICT DO`` come later in theirs). ``CREATE
    [OR REPLACE] FUNCTION`` and ``PROCEDURE`` are read anywhere in the
    tokens, so no outer statement can carry one; comments are no tokens.

    Args:
        statement: The call's one statement.

    Returns:
        True when the statement carries such a body.
    """
    if statement.first_keyword == 'do':
        return True
    for index in range(len(statement)):
        if statement.word(index) != 'create':
            continue
        after = index + 1
        if statement.word(after) == 'or' and statement.word(after + 1) == 'replace':
            after += 2
        if statement.word(after) in ('function', 'procedure'):
            return True
    return False


def _updates_settings(statement: Statement) -> bool:
    """
    Whether the statement holds ``UPDATE [ONLY] [pg_catalog.]pg_settings``, anywhere (a WITH, a rule's action).

    PostgreSQL's own rule on the pg_settings view turns that UPDATE into
    ``set_config(name, setting, false)``, with a name no rule here reads.

    Args:
        statement: The call's one statement.

    Returns:
        True when an UPDATE names pg_settings.
    """
    for index in range(len(statement)):
        if statement.word(index) != 'update':
            continue
        at = index + 1
        if statement.word(at) == 'only':
            at += 1
        # ONLY may take its relation in parentheses
        while statement.punct(at) == '(':
            at += 1
        # A qualified name (schema., or database.schema.): the relation's own name follows the last dot
        while statement.name(at) and statement.punct(at + 1) == '.':
            at += 2
        if statement.name(at) == 'pg_settings':
            return True
    return False


def _defines_over_settings(statement: Statement) -> bool:
    """
    Whether a CREATE or ALTER of a view or a rule names pg_settings anywhere.

    A view over pg_settings is updatable through PostgreSQL's update rule, so an UPDATE of the view sets what it
    names under another name. A table copied from it (CREATE TABLE ... AS) or a materialized view holds rows and no
    rule: it only reads, as any SELECT of pg_settings does.

    Args:
        statement: The call's one statement.

    Returns:
        True when the statement creates or alters a view (not a materialized one) or a rule, and names pg_settings.
    """
    if statement.first_keyword not in ('create', 'alter'):
        return False
    head = statement.words(8)
    if 'materialized' in head or not ('view' in head or 'rule' in head):
        return False
    return any(statement.name(index) == 'pg_settings' for index in range(len(statement)))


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
    # Step 0: on a PostgreSQL target (hosted), no body the rules cannot read, with the same words on every path; and
    # no UPDATE of pg_settings, which sets what it names
    if statement.dialect == 'postgresql':
        if _carries_unread_body(statement):
            raise StatementError(UNREAD_BODY_REFUSAL)
        if _updates_settings(statement) or _defines_over_settings(statement):
            raise StatementError(SETTINGS_UPDATE_REFUSAL)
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
    # Step 3b: COPY to or from the client (psycopg2 refuses both once the server has started the COPY, which left a
    # backend mid-COPY until the gate's budget closed it: refused before it is sent)
    if _copies_with_the_client(statement):
        raise StatementError(CLIENT_COPY_REFUSAL)
    # Step 4: a lock that would outlive the transaction, or a function that runs a query given as text
    refusal = _call_refusal(
        statement.text,
        zip(statement._kinds, statement._starts, statement._ends),
        statement.dialect == 'postgresql',
    )
    if refusal:
        raise StatementError(refusal)
    # Step 5: a read takes no procedure and no anonymous block
    if read_path and statement.first_keyword in ('call', 'do'):
        raise StatementError('A read, explain or cursor takes no CALL or DO.')
    # Step 6: EXECUTE of a prepared statement, while EXECUTE_REFUSED holds, also behind EXPLAIN
    # and as CREATE TABLE ... AS EXECUTE
    if EXECUTE_REFUSED and _executes_prepared(statement):
        raise StatementError(
            'This door refuses EXECUTE of a prepared statement: send the statement itself (with $1..$n and its '
            'values) instead. A prepared statement does not survive the connection pooler from one call to the next.'
        )


__all__ = [
    'BOUND_SETTINGS',
    'SETTINGS_UPDATE_REFUSAL',
    'UNREAD_BODY_REFUSAL',
    'PINNED_SETTINGS',
    'DIALECTS',
    'MAX_STATEMENT_CHARS',
    'WIRE_YIELD_TOKENS',
    'NUMBER',
    'PARAM',
    'PUNCT',
    'QUOTED',
    'GUARD_AHEAD',
    'GUARD_BYTES',
    'GUARD_CHUNK',
    'GUARD_LENS',
    'GUARD_PART',
    'GUARD_PARTS',
    'GUARD_ALIAS',
    'GUARD_ROW',
    'GUARD_TOTAL',
    'QUERY_TEXT_FUNCTIONS',
    'RETURNING_NAME',
    'ROWS_DECLARE',
    'EXECUTE_REFUSED',
    'SET_CONFIG_UNREAD_REFUSED',
    'ROWS_CURSOR',
    'ROWS_FETCH',
    'ROWS_NONE',
    'ROWS_RETURNING',
    'SEMICOLON',
    'SESSION_ADVISORY_LOCKS',
    'SESSION_CLEAR',
    'SESSION_RESET',
    'ISOLATION_LEVELS',
    'TransactionModes',
    'begin_modes',
    'isolation_level',
    'set_transaction_modes',
    'POOLER_TRACKED',
    'session_reset',
    'transaction_head',
    'STRING',
    'WORD',
    'Statement',
    'StatementError',
    'CLIENT_COPY_REFUSAL',
    'WireCheckTimedOut',
    'Token',
    'DeclarePlan',
    'FetchPlan',
    'chunk_columns',
    'chunk_guard',
    'chunked_query',
    'cumulative_guard',
    'declare_plan',
    'declare_statement',
    'fetch_plan',
    'fetch_text',
    'guard_suffix',
    'guarded_query',
    'null_guard',
    'describe_statement',
    'declare_query',
    'guard_columns',
    'GUARD_COLUMN',
    'GUARD_OVER',
    'GUARD_NEAR',
    'near_rows',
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
    'wire_check_values',
]
