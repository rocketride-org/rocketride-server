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
The database door's backend: one handle's connection to one target (R7, plan Appendix K §7.1, §7.2).

The doors listener (:mod:`ai.egress.doors.service`) builds one
:class:`DatabaseBackend` per handle of ``self.database`` and calls it on its
worker pool, one operation at a time. The backend runs R10's
:class:`~ai.common.database.db_connection.PipeConnection` on the server side:
one connection per handle, no pool, the transaction held across operations.

How each operation (``gw.db.<op>``, interface §2) maps onto it:

============  ==================================================================
``execute``   No transaction open: ``PipeConnection.unit`` (committed on
              success, rolled back on any failure, an overflow and a timeout
              included). A transaction open: ``PipeConnection.execute``, which
              runs it in the transaction and maps savepoint statements onto
              its managed savepoints.
``read``      No transaction open: ``PipeConnection.connection`` (or
              ``generated``) made read-only by ``read_only_connection``. A
              transaction open: ``PipeConnection.discarded``, a savepoint always
              rolled back, made read-only inside it, so the read sees the
              transaction's writes and a failure leaves them.
``explain``   ``EXPLAIN`` the same way as ``read``; a failure is the answer
              ``{valid: False, error}``, never the caller's transaction's end.
``schema``    The SQLAlchemy inspector on the handle's connection, cached per
              target for 60 s (outside a transaction only), the cache held
              to :data:`SCHEMA_CACHE_BYTES`.
``begin``     ``PipeConnection.begin``, within the binding's cap on open
              transactions (``busy`` past it), with the transaction's
              ``isolation``, ``readOnly`` and ``deferrable`` in its opening
              message; a node's ``SET TRANSACTION`` as the
              transaction's first statement, or ``BEGIN ... ISOLATION LEVEL``,
              sets the same.
``commit``    ``PipeConnection.finish(commit=True)``, its COMMIT watched
              under :data:`COMMIT_TIMEOUT` by the gateway (PostgreSQL holds a
              COMMIT to no statement_timeout).
``rollback``  ``PipeConnection.finish(commit=False)``.
``cursor_*``  Not the PipeConnection at all: a cursor runs on a connection of
              its own (``cursor_open``, ``cursor_fetch``, ``cursor_close``),
              one read-only transaction and one snapshot from open to close,
              read page by page within the caps. See :meth:`DatabaseBackend._cursor_open`.
============  ==================================================================

One statement per call, on every path: the node's text is read by
:mod:`ai.common.database.statements` before anything is sent, and more than one
statement, text the scanner does not fully understand, or a statement its
rules refuse (one that ends a transaction or changes the door's bounds) is a
``ValueError`` refusal. On SQLite the driver's own rule is the second line.

Every PostgreSQL transaction the door runs starts with its bounds, all ``SET
LOCAL`` (in SaaS the connection is a PgBouncer client in transaction mode, so
nothing session-level is ever sent): ``standard_conforming_strings = on``
and ``client_encoding = 'UTF8'`` (so the server reads the text as the
scanner did; ``client_encoding=UTF8`` is also a connect parameter) and
``statement_timeout``, and, on a server of 14 or later that takes it,
``client_connection_check_interval`` (:data:`CLIENT_CHECK_INTERVAL`), so a
statement whose client the door cut off is ended by the server. Inside the
node's own transaction they are sent again before each of its statements.

Behind a transaction pooler the server connection a unit runs on was another
client's a moment before, and a session object outlives the transaction that
made it (a ``DECLARE ... WITH HOLD`` cursor, a temporary table, which
shadows a real one for an unqualified name since pg_temp comes first in the
search_path, a prepared statement, a LISTEN, a session advisory lock), and
so does a session-level SET (a search_path above all). So every unit and
transaction the door opens on PostgreSQL (an execute's unit, the node's
begin, a read, an explain, a cursor) first states its transaction's
isolation and DEFERRABLE (READ COMMITTED and NOT DEFERRABLE, or the node's
begin modes; psycopg2's BEGIN took the session's defaults before any door
statement, and RESET ALL leaves the running transaction's alone) and
resets the session's settings (:func:`_pg_session_reset`: RESET
SESSION AUTHORIZATION, RESET ROLE, RESET ALL, then the settings a pooler
tracks set back to the values the door's connection opened with, which
RESET ALL would give the server connection's: so a node's session SET of
TimeZone or application_name lasts one unit too), then pins
its bounds, then clears the session's objects
(:data:`~ai.common.database.statements.SESSION_CLEAR`), all in the message
it sends first, before the node's first statement: no round trip more. A
read, an explain, a door cursor and a schema reflection end in a rollback,
which would undo the reset and the clear, and ``UNLISTEN *`` takes effect
only when its transaction commits; so every one of these messages, an
execute's unit and the node's begin too, commits the reset and the clear
first and opens the unit's or the node's own transaction after them
(``COMMIT; BEGIN`` in the same message, :data:`_PG_RECOMMIT`), still one
round trip: the node's first statement never sees, in
``pg_listening_channels()``, a channel an earlier client listened to.
Before a COMMIT the door sends anyway (the node's commit) it is sent again in
that message; an execute unit whose statement can itself leave such an object
(:func:`_leaves_session_objects`) sends it once more before its COMMIT, one
round trip. Inside the node's own transaction nothing is cleared, so what the
node makes there (a held cursor it FETCHes, a temporary table) lives for that
transaction. The consequence, stated in the nodes' READMEs: such an object,
and a session-level SET of the node's, lives for one unit or transaction,
never for the handle's life, whether a pooler stands between or not. A schema
reflection outside the node's transaction clears too, with its first
statement (:meth:`DatabaseBackend._schema_limit`): SQLAlchemy lists the
default schema's tables by ``pg_table_is_visible``, so a temporary table
would hide the real table of its name from the reflection, which every
handle of the target shares through the cache.

On SQLite a progress handler interrupts a
statement at its deadline, and every connection (the handle's and each
cursor's) is confined to its own file by
:func:`ai.egress.doors.sqlite_guard.guard`.

An operation has ONE deadline, its timeout from when it starts, however many
statements it sends: on PostgreSQL every FETCH is sent under
the time LEFT of it (``SET LOCAL statement_timeout`` again before each,
:meth:`DatabaseBackend._pg_time_left`), so no FETCH outlives its operation,
and a bound the node's SQL lifted from inside the database (a function running
``set_config('statement_timeout', '0', true)``) holds again from the next
FETCH. A COMMIT is held to no statement_timeout at all: PostgreSQL disables it
before it commits (finish_xact_command() before CommitTransactionCommand()), so
deferred triggers run unbounded there, and only the gateway's watchdog ends
them, armed under the commit's own bound (:data:`COMMIT_TIMEOUT`, on commit
and on an execute of COMMIT alike; a cut commit's words name it). Within
one statement (a single FETCH, a COMMIT) the watchdog is the
backstop, through :meth:`DatabaseBackend.cancel`: the gate's cancel, then the
socket closed under the operation and its gate with it, which the server's
client check then ends (14+). Every FETCH means every one the door sends: the
door's own cursor's pages, a read's batches, and each FETCH a node's FETCH or
MOVE becomes (its logical rows, a drain, an unwrapped cursor's one-row
FETCHes), and the statements the door adds around a node's DECLARE.

Every PostgreSQL connection goes through a gate of its own
(:mod:`ai.egress.doors.pg_gate`): libpq connects to the gate on loopback, the
gate logs in to the target, and every row the server sends is framed by the
gate before libpq reads a byte of it. The door arms each statement before it
is sent (:meth:`DatabaseBackend._arm`) with the reply bytes it has left (the
cap less what the operation keeps), the operation's deadline, and the mode:
``keep``, or ``pass`` for a FETCH whose rows it will not keep (a MOVE's, the
rows before a FETCH ABSOLUTE, a drain: each column over 1 KiB comes NULL).
Past the budget (1.5 wire bytes a reply byte) the row and every later row of
the statement come NULL, and the gate flags it; a statement whose rows the
process's byte pool could not take within its wait's bound (``RR_DOORS_POOL_WAIT``,
or the deadline when it comes first) is flagged too. The door reads the flag
right after the statement returns and before any row of it is read,
and refuses it: past the budget as an overflow in today's words; short of
memory in words exact for where it stands (:meth:`DatabaseBackend._flagged_failure`):
``busy`` when nothing the node can see changed (the door's own read, or a
unit no row of which had moved), ``aborted`` inside the node's transaction,
a commit's unknown outcome once a unit's COMMIT was sent, else ``timeout``
(its unit rolled back). So the row bytes that reach libpq in one statement
are bounded on every path, guarded or not, whatever a node swapped or forged
under a cursor's name. Each refusal for memory is answered with class
``memory``, its words naming the limit that held it: the server's pool, or
the pipeline's, the org's or the person's share (``memory`` rule 8). No
operation is ever cancelled for memory.

The text the driver gets is built from the scanner's own tokens
(:func:`~ai.common.database.statements.driver_sql`), never through SQLAlchemy's
``text()``, which reads ``:name`` inside strings, comments and quoted
identifiers as a bind of its own: psycopg2 gets ``%(pN)s`` at each
``$n`` and every other ``%`` doubled, sqlite3 ``?``. The text exactly as it
goes on the wire (psycopg2's ``mogrify``; SQLite's text) is scanned again on
every path and must be the one statement the door judged
(:func:`~ai.common.database.statements.one_wire_statement`).

Rows are read as they arrive, each checked against the caps before the next
is fetched, by construction rather than by keyword:

- PostgreSQL, on every path (execute, read, cursor), as
  :func:`~ai.common.database.statements.row_route` says: a query, and anything
  it does not place, through a server-side cursor (``DECLARE ... CURSOR
  FOR``, psycopg2's named cursor; a statement ``DECLARE`` refuses is no query,
  and the door answers so in words naming the rule); DML ... RETURNING (and a
  query beside a data-modifying WITH) as ``WITH rr_returning AS (<it>) SELECT
  * FROM rr_returning LIMIT <maxRows + 1>`` on the plain cursor, since
  PostgreSQL refuses a data-modifying WITH in ``DECLARE`` ("DECLARE CURSOR
  must not contain data-modifying statements in WITH"): what remains is that
  libpq holds at most maxRows + 1 of its rows, each checked after; a
  statement with no rows by its grammar, or one row of a utility, as it is.
- The SERVER bounds the bytes it sends, so no FETCH
  of any size holds more than a cap, whatever the client's batch. A query is
  described first (``LIMIT 0``: its columns, nothing run), then read under a
  guard that renames its columns by position, sizes each row once, and sends
  an over-cap row's values NULL with a flag, so its data never goes on the
  wire:

  - every query: a read's and execute's, whose whole result must fit the
    cap (the door refuses past :data:`MAX_RESULT_BYTES` of the reply's JSON,
    as it is written), and the door's own cursor and a node's own DECLARE
    (NO SCROLL), read page by page with no cap on the total:
    :func:`~ai.common.database.statements.chunk_guard` (a
    read's and execute's too, so their large rows are joined
    from parts and written with no str of them, as a cursor's are). No
    window, so the server holds the row it is sending and nothing ahead of
    it (a first FETCH that waits for one row). PostgreSQL keeps a FETCH's
    whole result in the portal's store, under work_mem and spilling past
    it, so the door sizes each FETCH by the sizes of the rows read so far
    (:class:`_Sizes`): no more than the session's work_mem holds and no more
    than :data:`BATCH_WIRE_BYTES` on the wire, the smaller (so a node's
    ``SET LOCAL work_mem`` never widens the door's batch): it adds no
    server-side buffering beyond one FETCH's result. A row up to
    :data:`_CHUNK_BYTES` is sent whole, a larger one as parts of its columns'
    texts, joined by the reader (:class:`_Parts`), so every row on the wire
    is bounded and a FETCH of :func:`_chunk_fetch_rows` rows holds no more
    than the cap. A node's FETCH and MOVE count logical rows
    (:meth:`DatabaseBackend._logical`), and a guarded cursor is read as the
    guard's only while its identity (pg_cursors' creation_time and
    is_scrollable, read after the door's DECLARE) still matches. A cursor
    that locks rows, may be simply updatable (left unwrapped so
    WHERE CURRENT OF works), is BINARY or SCROLL, or is declared with neither
    SCROLL nor NO SCROLL over a plan PostgreSQL lets scroll backward
    (:meth:`DatabaseBackend._declare_undeclared`; declaring it NO SCROLL makes
    it fast): one row a FETCH, each bounded by its gate's budget;
  - DML ... RETURNING cannot be described without running it: the RETURNING
    guard (:func:`~ai.common.database.statements.cumulative_guard`) sends no row
    past the one whose running size passes the cap; that one is sent whole,
    within its gate's budget.
  - Every PostgreSQL value of a type psycopg2 converts is read as raw text
    (:data:`_RAW_TEXT_OPTION`) and written from that text straight to the
    reply's JSON (:class:`_Plan`, the types decided once per
    result, from its description), counted as it is written and stopped at
    the cap, with no Python object kept per element (a numeric[] never
    becomes a list of Decimals, a json value never dicts): the same bytes as
    psycopg2's value through the wire's codec. A kept row is held as its
    reply bytes, what is counted (:func:`_as_row`).

  The client's batch (:meth:`DatabaseBackend._batch`) then decides only round
  trips: the R386 residual is gone.
- SQLite: one row at a time, and every connection's ``SQLITE_LIMIT_LENGTH`` is
  :data:`~ai.egress.doors.backend.MAX_RESULT_BYTES`
  (:func:`ai.egress.doors.sqlite_guard.guard`), so no one value is larger; a
  row whose values together pass the cap is refused as it is read, before it
  is shaped. SQLite builds the row before Python sees it, so one row of many
  values of up to that size each is held once.

A statement over its timeout inside the node's own transaction answers
``aborted`` on both dialects: PostgreSQL leaves the transaction
aborted, and the SQLite handle records it as aborted (the interrupt may have
rolled it back) and answers as PostgreSQL does until a rollback.

Placeholders are ``$1..$n`` on both dialects: only the scanner's PARAM tokens
(never a ``$n`` inside a literal, an identifier, a dollar-quoted body or a
comment), bound as each driver takes them (above).

A failure leaves as :class:`~ai.egress.doors.backend.DoorQueryFailure` with
its kind (R10's errors by class, a database error as ``query`` in
``format_db_error``'s words); a connect or login failure as
:class:`~ai.egress.doors.backend.DoorConnectFailure` in a fixed sentence.
The door's own words, its log lines and its connect failures
never carry the statement, a bound value, the target's URL, or the driver's
connect text (host, address, port, role, database). A database error is the
database's own sentence with the statement stripped, and that sentence may
quote a value the statement bound (PostgreSQL's ``invalid input syntax for
type integer: "abc"`` for ``SELECT $1::int`` with ``abc``): the node's own
value, sent back to the node.
"""

from __future__ import annotations

import base64
import binascii
import codecs
import itertools
import json
import logging
import math
import os
import re
import secrets
import socket
import sys
import threading
import time
from collections import OrderedDict, deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from datetime import time as clock_time
from decimal import Decimal
from json.encoder import ESCAPE_DCT, encode_basestring
from typing import Any, Callable, Deque, Dict, FrozenSet, Iterator, List, Optional, Set, Tuple

from sqlalchemy import create_engine, event, inspect
from sqlalchemy.engine import Connection, Engine, make_url
from sqlalchemy.engine.url import URL
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from ai.common.database.db_connection import (
    _SAVEPOINT_STMT,
    GENERATED_QUERY_IN_TRANSACTION,
    AbortedCommitError,
    GeneratedQueryInTransactionError,
    NoTransactionOpenError,
    PipeConnection,
    TransactionAbortedError,
    TransactionLostError,
    TransactionNotCommittedError,
    _transaction_aborted,
)
from ai.common.database.db_global_base import format_db_error, read_only_connection, sqlite_read_only_statements
from ai.common.database.statements import (
    NUMBER,
    ROWS_CURSOR,
    ROWS_DECLARE,
    ROWS_FETCH,
    ROWS_NONE,
    ROWS_RETURNING,
    PINNED_SETTINGS,
    POOLER_TRACKED,
    SESSION_CLEAR,
    DeclarePlan,
    TransactionModes,
    begin_modes,
    isolation_level,
    set_transaction_modes,
    Statement,
    StatementError,
    WireCheckTimedOut,
    chunk_columns,
    chunked_query,
    declare_plan,
    declare_query,
    declare_statement,
    describe_statement,
    driver_sql,
    fetch_plan,
    fetch_text,
    first_keyword,
    guard_suffix,
    one_wire_statement,
    parse_statement,
    refuse_statement,
    returning_statement,
    row_route,
    session_reset,
    transaction_head,
    transaction_verb,
    wire_check_values,
)

from . import RawJSON, sqlite_guard
from .charge import (
    ESCAPE_RATE,
    FAMILY_FACTORS,
    GROWTH_RATE,
    GROWTH_STEP,
    CHARGE_JSON,
    Charge,
    Reply,
    json_text_cost,
    row_charge,
)
from .backend import (
    forget_frames,
    CANCEL_GRACE_SECONDS,
    DIALECTS,
    KIND_ABORTED,
    KIND_ABORTED_COMMIT,
    KIND_BUSY,
    KIND_CURSOR_GONE,
    KIND_GENERATED_IN_TRANSACTION,
    KIND_LOST,
    KIND_NO_TRANSACTION,
    KIND_NO_TRANSACTION_WORK,
    KIND_NOT_COMMITTED,
    KIND_OVERFLOW,
    KIND_QUERY,
    KIND_TIMEOUT,
    MAX_CURSOR_SECONDS,
    MAX_EXECUTE_TIMEOUT,
    MAX_OPEN_CURSORS_PER_HANDLE,
    MAX_RESULT_BYTES,
    MAX_ROWS,
    MAX_TIMEOUT,
    WRITE_DEADLINE,
    DoorConnectFailure,
    DoorMemoryFailure,
    DoorQueryFailure,
    DoorRefusal,
    DoorTargetMissing,
    Target,
    sqlite_probe_uri,
)
from .memory import (
    LIMIT_OVERSIZE,
    LIMIT_POOL,
    WaitBudget,
    gate_limit,
    gate_wait_limit,
    gate_waited,
    short_of,
    waits_took_timeout,
)
from .prequote import prequote_values, wire_values
from .values import ESCAPE, ESCAPED_KEYS, decode_params, encode_value

_log = logging.getLogger(__name__)

# ==== Limits and defaults (§7.2) =============================================


#: Transactions one binding (one pipe's request, ``Target.slot_key``) may have open at once in this server process,
#: across its database handles (C13; the vector door counts its own in the same table). A ``begin`` past it answers
#: ``busy`` (retryable: nothing was begun, nothing changed), never a refusal. Counted per binding, not per target,
#: so the pipes of an org never share it; a cursor holds none (it is bounded by its handle,
#: MAX_OPEN_CURSORS_PER_HANDLE). The real limit is the pooler's server connections per database, which the door
#: cannot read: so the default is what one hosted pooler instance gives a database, 3
#: (k8s-apps/datacore/base/pooler.yaml: max_db_connections 3 PER INSTANCE; the 2 instances are not 6 for one
#: client, whose connection lands on one instance), and it MUST match that pooler's max_db_connections whenever the
#: pooler's changes. RR_DOORS_MAX_TRANSACTIONS is the self-hosted knob. A transaction past the pooler's own bound
#: (another binding of the same database holding its connections) waits there, then the pooler ends the connection
#: at query_wait_timeout: answered busy, naming this limit (_POOLER_FULL).
DEFAULT_OPEN_TRANSACTIONS = 3


def max_open_transactions(environ: Any = os.environ) -> int:
    """
    The open-transaction bound per binding: ``RR_DOORS_MAX_TRANSACTIONS``, else :data:`DEFAULT_OPEN_TRANSACTIONS` (3).

    Args:
        environ: The environment it is read from.

    Returns:
        A positive count; the default when the variable is unset, empty, not a whole number or below 1.
    """
    try:
        value = int(str(environ.get('RR_DOORS_MAX_TRANSACTIONS', '') or '').strip())
    except ValueError:
        return DEFAULT_OPEN_TRANSACTIONS
    return value if value >= 1 else DEFAULT_OPEN_TRANSACTIONS


MAX_OPEN_TRANSACTIONS = max_open_transactions()

#: A COMMIT's bound, in seconds: what the gateway's watchdog cuts a commit
#: at, and what a cut commit's words name. PostgreSQL itself holds a COMMIT to no statement_timeout:
#: finish_xact_command() disables it before CommitTransactionCommand(), so deferred triggers run unbounded there and
#: only the watchdog's cancel ends them. The gateway's commit lane waits for a slot for the same (its ceiling,
#: ``service._wait_seconds``). An execute of COMMIT is bound by the same, whatever timeout it names.
COMMIT_TIMEOUT = MAX_EXECUTE_TIMEOUT

#: How often, in milliseconds, the server checks that the door is still connected while a statement of the door's
#: runs (``client_connection_check_interval``, PostgreSQL 14+, set ``SET LOCAL`` in every transaction the door runs;
#: probed). The orphaned-statement case: the watchdog or a close cancels an operation, the gate's cancel
#: does not land, and the door shuts the socket after CANCEL_GRACE_SECONDS (2 s); the server then ends the statement
#: at its next check, so within about 2 s + 2 s of the cancel. 2000: the same order as that grace, so the server's
#: end follows the door's within one more grace; each check is one poll of the backend's socket while it runs a
#: statement, nothing when idle, so a shorter interval would cost little but buy nothing the grace does not already
#: hold back. On a server before 14, or on a platform whose server refuses a non-zero value (it needs POLLRDHUP or
#: kqueue: PostgreSQL 14 on Linux only, 15+ also on macOS and the BSDs, never on Windows), nothing is set and a
#: statement cut off that way runs to its end or its own timeout, as before.
CLIENT_CHECK_INTERVAL = 2000

#: The first server_version_num that has client_connection_check_interval.
_CLIENT_CHECK_SINCE = 140000

#: Whether a target's server takes a non-zero client_connection_check_interval, by the target's key: probed once a
#: process (:func:`_probe_client_check`), since a server that cannot check its client refuses the value (its check
#: hook: "must be set to 0 on this platform"), which would abort every transaction the door set it in.
_client_check_lock = threading.Lock()
_client_check_taken: Dict[str, bool] = {}

#: The probe: the setting set for the probe's own transaction only, then rolled back.
_CLIENT_CHECK_PROBE = (
    f"SELECT pg_catalog.set_config('client_connection_check_interval', '{int(CLIENT_CHECK_INTERVAL)}', true)"
)

#: PostgreSQL's SQLSTATE for a setting's value its check refuses (invalid_parameter_value).
_PG_INVALID_PARAMETER = '22023'

#: ``maxRows`` when the request names none: ``execute`` the cap itself, ``read`` the node's default.
DEFAULT_EXECUTE_ROWS = MAX_ROWS
DEFAULT_READ_ROWS = 250

#: ``timeout`` when the request names none, in seconds.
DEFAULT_EXECUTE_TIMEOUT = MAX_TIMEOUT
DEFAULT_READ_TIMEOUT = 30.0

#: The time limits of the operations that take none: an ``EXPLAIN`` and each catalog query of a schema reflection.
EXPLAIN_TIMEOUT = 30.0
SCHEMA_TIMEOUT = 60.0

#: The whole of one schema reflection, every catalog query of every table, in seconds.
SCHEMA_TOTAL_SECONDS = 120.0

#: How long a target's reflected schema is served from the cache, in seconds.
SCHEMA_TTL = 60.0

#: Bytes the schema cache holds at most, counted as its reflections' Python objects (:func:`_held_bytes`); past
#: it the oldest entry goes first. The cache is shared by every handle of the process and has no operation to be
#: charged to (charging one org's cap would count a shared schema against whichever org read it first), so it sits
#: beside the byte pool with a fixed size of its own. A usual target (tens of tables of tens of columns, about 500
#: bytes a column as objects) holds some hundreds of KB, so 32 MiB keeps a hundred or more of them, and eight at
#: :data:`SCHEMA_ENTRY_BYTES`, while staying under 2% of the default 2 GiB pool.
SCHEMA_CACHE_BYTES = 32 * 1024 * 1024

#: Bytes one target's reflection may hold and still be cached (:func:`_held_bytes`): about 8,000 columns, a few
#: hundred tables. A larger one (up to :data:`MAX_RESULT_BYTES` of reply) is answered and reflected again on its
#: next read, rather than pushing every other target's schema out of the cache and still not fitting it.
SCHEMA_ENTRY_BYTES = 4 * 1024 * 1024

#: The PostgreSQL connect timeout, in seconds: a target that does not answer fails the operation, not the worker.
_CONNECT_TIMEOUT = 10

#: SQLite virtual-machine steps between two looks at the deadline.
_PROGRESS_STEPS = 1000

#: Rows fetched from a PostgreSQL server-side cursor in one round trip at most; fewer when the bytes left hold
#: fewer at the largest row seen. SQLite rows are fetched one at a time.
_FETCH_BATCH = 500


def _key_bytes(columns: Optional[List[str]]) -> int:
    """The bytes an object row's keys add to it in the reply: each name, quoted, with its colon and comma."""
    return sum(len(str(column)) + 4 for column in columns or [])


#: A row larger than this, once read, makes every later fetch of that result one row, as the graph
#: and vector doors fetch: a full batch of rows this size is the whole cap.
FETCH_ROW_THRESHOLD = MAX_RESULT_BYTES // _FETCH_BATCH

#: PostgreSQL's SQLSTATE for a cancelled statement (``statement_timeout``).
_PG_QUERY_CANCELED = '57014'

#: The SQLSTATEs with which ``DECLARE ... CURSOR FOR`` refuses a statement that is no query: a syntax error (any
#: statement but a SELECT, VALUES, TABLE or WITH ... SELECT; SELECT ... INTO) and a feature not supported (a
#: data-modifying WITH). A query's own syntax error carries the first too, so the words say both.
_PG_NOT_A_CURSOR_QUERY = ('42601', '0A000')

#: What PostgreSQL says, with SQLSTATE 0A000, when a relation's rules cannot run in a data-modifying WITH
#: (rewriteHandler.c: "DO INSTEAD NOTHING rules ...", "conditional DO INSTEAD rules ...", "DO ALSO rules ...",
#: "multi-statement DO INSTEAD rules are not supported for data-modifying statements in WITH"): the RETURNING
#: wrapper is then sent again unwrapped, as before the doors. Any other 0A000 is no rules refusal and is answered.
_PG_RULES_IN_WITH = 'rules are not supported for data-modifying statements in WITH'

#: How :meth:`DatabaseBackend._run` retries a RETURNING wrapper the relation's rules refused: in a savepoint of its
#: own (inside the node's transaction), by a fresh unit (outside one), or not at all (a read, a cursor); and the
#: retry itself, which sends the statement unwrapped.
_RULES_SAVEPOINT = 'savepoint'
_RULES_UNIT = 'unit'
_RULES_UNWRAPPED = 'unwrapped'

#: The door's savepoint around a RETURNING wrapper inside the node's transaction.
_WRAP_SAVEPOINT = 'rr_returning_wrap'

#: The door's savepoint around the guarded DECLARE that replaces an undeclared cursor PostgreSQL made NO SCROLL.
_REDECLARE_SAVEPOINT = 'rr_redeclare'

#: Around a guarded DECLARE: the session's jit kept aside, then off; and after it, the prior value back. The
#: planner fixes a plan's JIT when it plans it (the plan carries its jit flags, and the executor
#: compiles at its start, in the DECLARE), and the guard's set-returning function is estimated at 1,000 rows a
#: call, which pushes the guard's cost past jit_above_cost on a query that has no JIT of its own (158.8 ms of JIT
#: against a 6.8 ms query). Only that DECLARE sees jit off; the one case it changes is a query that would have had
#: JIT itself. The value is kept in a custom setting of the transaction (``rr.jit``, emptied after), so a value
#: the node set is put back as it was, whatever it is.
_JIT_OFF = "SELECT pg_catalog.set_config('rr.jit', pg_catalog.current_setting('jit'), true); SET LOCAL jit = off"
_JIT_BACK = (
    "SELECT pg_catalog.set_config('jit', pg_catalog.current_setting('rr.jit'), true), "
    "pg_catalog.set_config('rr.jit', '', true)"
)

#: Whether PostgreSQL lets a cursor scroll: SCROLL, or, declared with neither SCROLL nor NO SCROLL, its plan can
#: scan backward (and it locks no row). pg_cursors lists the session's own open cursors; reading it needs no grant.
#: The node owns the session's search_path, so every name and operator here is pg_catalog's, written so:
#: an operator ``=`` of the node's own schema can never answer for the door.
_SCROLLABLE = 'SELECT is_scrollable FROM pg_catalog.pg_cursors WHERE name OPERATOR(pg_catalog.=) %(name)s'

#: A node cursor's identity as the door checks it: the portal's creation_time (the
#: start of the statement that made it, which a node cannot give a portal it opens later under the same name: a
#: same-message forge fails "cursor already exists") and its scrollability, read in a statement of its own
#: after the door's DECLARE and again before a FETCH that follows any other statement (DatabaseBackend._verify).
#: The time is read as text in one fixed form, in UTC to the microsecond, so a DateStyle or a
#: TimeZone the node sets between the two reads never changes it; every name and operator is pg_catalog's.
_CURSOR_IDENTITY = (
    "SELECT pg_catalog.to_char(pg_catalog.timezone('UTC', creation_time), 'YYYY-MM-DD HH24:MI:SS.US'), is_scrollable "
    'FROM pg_catalog.pg_cursors WHERE name OPERATOR(pg_catalog.=) %(name)s'
)

#: The first server_version_num that refuses to rewind a NO SCROLL cursor; before it, the door refuses
#: such a rewind itself, in PostgreSQL 15's words (_PG_SCAN_FORWARD).
_NO_SCROLL_REWIND_REFUSED = 150000

#: PostgreSQL 15's own sentence for a FETCH or MOVE that would scan a NO SCROLL cursor backward (its primary message).
_PG_SCAN_FORWARD = 'cursor can only scan forward'

#: The operations that are the door's own reads: a statement of theirs the byte pool could not take in time
#: answers busy (nothing the node can see changed), never timeout.
_READ_OPS = frozenset(('read', 'explain', 'schema', 'cursor_open', 'cursor_fetch', 'cursor_close'))


class _WrapRefused(Exception):
    """The RETURNING wrapper was refused for the relation's rules in a unit: the unit rolled back, run it again unwrapped."""


class _Flagged(Exception):
    """
    A FETCH of the door's own cursor that its gate cut: :meth:`DatabaseBackend._cursor_fetch` closes the cursor.

    Attributes:
        flag: The gate's flag, ``over_cap`` or ``memory``.
    """

    def __init__(self, flag: str) -> None:
        """Hold the flag."""
        super().__init__(flag)
        self.flag = flag


def _rules_refused_wrapper(exc: BaseException) -> bool:
    """Whether a failure is PostgreSQL refusing a data-modifying WITH for the relation's rules (:data:`_PG_RULES_IN_WITH`)."""
    return _pg_code(exc) == '0A000' and _PG_RULES_IN_WITH in str(getattr(exc, 'orig', None) or exc)


#: Every session setting the door depends on, pinned first in every transaction the door runs (``SET LOCAL``
#: only, which survives transaction pooling), from the one list (``statements.PINNED_SETTINGS``, where each is
#: explained, and which settings are deliberately the node's own): the scanner reads ``'...'`` with backslash
#: literal and the text as UTF-8, and the shapers read intervals, dates, bytea and floats in the one
#: format each expects, whatever a tenant set as its role's default. Then the memory settings put back
#: (:data:`_PG_MEMORY_PINNED`).

#: The memory settings put back to their reset value (the server's, the database's or the role's; what the session
#: would have had with no SET at all) before every statement and FETCH the door sends, ``SET LOCAL`` (set_config's
#: third argument): a value changed by any route in an earlier statement of the node's transaction, or by a FETCH's
#: earlier one, never reaches the next. One statement over pg_settings, which lists only the settings the server
#: has, so it runs on every version (hash_mem_multiplier and logical_decoding_work_mem came with 13). temp_buffers
#: is not among them: PostgreSQL refuses to change it once the session used a temporary table.
PG_MEMORY_SETTINGS = ('work_mem', 'hash_mem_multiplier', 'maintenance_work_mem', 'logical_decoding_work_mem')
#: The first server_version_num with hash_mem_multiplier and logical_decoding_work_mem.
_PG_MEMORY_SINCE = 130000

#: The settings of PG_MEMORY_SETTINGS every server the door reaches has.
_PG_MEMORY_EVERYWHERE = ('work_mem', 'maintenance_work_mem')


def _pg_memory_pins(version: int) -> str:
    """
    The memory settings put back for a connection's server: ``SET LOCAL <name> TO DEFAULT`` for each it has.

    ``TO DEFAULT`` is the reset value, what the session would have had with no SET at all. The version is the
    server_version_num psycopg2 holds from the connect; when it is not known (0), the one statement over
    pg_settings (:data:`_PG_MEMORY_PINNED`), which names only the settings the server has.
    """
    if not version:
        return _PG_MEMORY_PINNED
    names = PG_MEMORY_SETTINGS if version >= _PG_MEMORY_SINCE else _PG_MEMORY_EVERYWHERE
    return '; '.join(f'SET LOCAL {name} TO DEFAULT' for name in names)


#: The pins by a connection's server version: how the text is read, then the memory settings put back.
def _pg_pins(version: int) -> str:
    """The door's pins for a connection whose server is ``version`` (0: not known)."""
    return f'{_PG_TEXT_PINNED}; {_pg_memory_pins(version)}'


_PG_MEMORY_PINNED = (
    # Returns no row (set_config never returns NULL): no DataRow crosses the gate. OFFSET 0 keeps the name filter
    # inside, so set_config runs for the listed settings only
    'SELECT FROM (SELECT name, reset_val FROM pg_catalog.pg_settings WHERE name OPERATOR(pg_catalog.=) ANY (ARRAY['
    + ', '.join(f"'{name}'" for name in PG_MEMORY_SETTINGS)
    + ']::pg_catalog.text[]) OFFSET 0) AS s WHERE pg_catalog.set_config(s.name, s.reset_val, true) IS NULL'
)

_PG_TEXT_PINNED = '; '.join(f'SET LOCAL {name} = {value}' for name, value in PINNED_SETTINGS)
_PG_PINNED = f'{_PG_TEXT_PINNED}; {_PG_MEMORY_PINNED}'

#: A transaction the door means to write in (a unit of execute, the node's own begun transaction) is read-write
#: whatever the role's default_transaction_read_only: the first statement of the transaction, as PostgreSQL
#: requires of it. The door's reads pin ``transaction_read_only = on`` instead.
_PG_READ_WRITE = 'SET LOCAL transaction_read_only = off'

#: No startup ``options`` are sent: PgBouncer refuses a client's ``options`` startup parameter unless it is
#: configured to ignore it, which would end every door connection behind such a pooler. psycopg2 decides at the
#: connect whether to quote values as E'...' and never looks again, so a session whose
#: standard_conforming_strings is not on from the connect is REFUSED instead (_require_conforming_strings, as
#: R10 does): with the server's default, on, nothing changes; a default set off (which the door's rules no longer
#: let a node set) makes the door refuse the tenant's own sessions, and nothing is ever injected.
#: Where no such pooler stands between, that loss may be reversed by setting this True: and every door
#: connection starts with standard_conforming_strings on (a client's startup setting outranks the role's and the
#: database's defaults), so a database whose default is off is served; the check still refuses a session reporting off.
CONFORMING_STARTUP_OPTION = False

#: The startup option CONFORMING_STARTUP_OPTION sends.
_PG_CONFORMING_OPTION = '-c standard_conforming_strings=on'
#: A connection whose session reads a backslash in '...' as an escape: never used (the words R10 uses).
_PG_ESCAPING_SESSION = (
    'standard_conforming_strings is off on this session, so a backslash in a string is an escape and the '
    'statement cannot be checked: set it on (the role or database default), then try again.'
)

#: The first keywords of DDL that changes what the schema reflects (the schema cache's rule).
_DDL_WORDS = ('create', 'alter', 'drop')

# ==== Messages ===============================================================

_CLOSED = 'This database handle is closed.'

#: A connect or login failure, on the handle's connection or a cursor's: never the driver's text.
_CONNECT_FAILED = (
    'The database door could not connect to its database or log in to it. The server looks the connection up '
    'again on the next try.'
)

#: Work refused in a transaction a timeout aborted (SQLite's emulation of PostgreSQL's aborted state), or
#: one whose statement's rows the doors' byte pool could not take in time.
_TRANSACTION_ABORTED = (
    'An earlier statement ran past its timeout (or its rows could not be read for want of memory on the server) and '
    'aborted the transaction on this handle: roll it back, then begin again.'
)

#: Work refused in a PostgreSQL transaction an earlier statement aborted.
_PG_TRANSACTION_ABORTED = (
    'An earlier statement failed and aborted the transaction on this handle: roll it back (or roll back to a '
    'savepoint) before more work runs in it.'
)

#: A commit of an aborted transaction, on both dialects: the door refuses every statement that commits by itself,
#: so nothing of the transaction is in the database.
_ABORTED_COMMIT = (
    'Commit refused: an earlier statement aborted this transaction, so it was rolled back and nothing of it was '
    'committed. Begin again to retry.'
)

#: C13 as the database door answers it: ``busy``, retryable, nothing begun.
_TRANSACTIONS_BUSY = (
    'This pipe already has {limit} transactions open on its doors, the most one pipe may hold at once '
    '(MAX_OPEN_TRANSACTIONS): nothing was begun, and its open transactions are unchanged. Commit or roll back one '
    'of them, then begin again.'
)

# Why a cursor is gone (KIND_CURSOR_GONE): the words say which
_CURSOR_UNKNOWN = (
    'No cursor by that id is open on this handle: it was never opened here, or it ended (read to its end, closed, '
    'past its time bound, or closed with a handle the server has since reopened). Open a new one.'
)
_CURSOR_READ_TO_END = 'This cursor was read to its end and closed.'
_CURSOR_CLOSED = 'This cursor was closed.'
_CURSOR_HANDLE_CLOSED = 'This cursor was closed with its handle. Open a new one.'
_CURSOR_FAILED = 'The cursor failed while reading and was closed: {words}'
_CURSOR_ONE_ROW_TOO_LARGE = (
    'One row of the result is larger than {mib} MiB, the most one page may carry, so it cannot be returned; the '
    'cursor was closed.'
)
#: A cursor whose last fetch never handed its rows to the node, after the words of what stopped
#: it (the listener's, :meth:`DatabaseBackend.forfeit`, or :data:`_WHY_REPLY_FAILED`): it is never read on past them
_CURSOR_REPLY_LOST = (
    'This cursor was closed because its last fetch did not reach the node with its rows: {why}. The database may '
    'already have moved the cursor past those rows, and a cursor cannot go back to them, so it is not read on past '
    'them: open the cursor again (it reads from the first row).'
)
#: What stopped a fetch's rows when the door itself failed after the database moved the cursor.
_WHY_REPLY_FAILED = 'the server failed while it built the reply'

#: Why-gone records a backend keeps for cursors that ended, newest last, so a late fetch is told which.
_GONE_KEPT = 16

# The gate's words: a statement whose rows the doors' byte pool could not take within its wait's bound (the
# gate's ``memory`` flag; RR_DOORS_POOL_WAIT, or the operation's deadline when it comes first), and a gate
# that died

#: The gate's flag for a statement whose rows the byte pool could not take in time (pg_gate's FLAG_MEMORY).
_FLAG_MEMORY = 'memory'

#: Each memory refusal (:func:`_memory_failure`, class ``memory``): its kind, whether its words speak of a wait that
#: ended earlier in the operation (``was``; else ``is``), and the rest of its sentence after the words of the limit
#: that held it (:func:`~.memory.short_of`: the server's pool, or the pipeline's, the org's or the person's share).
#:
#: - ``busy``: nothing the node can see changed: the door's own read, or a unit (rolled back) no row of whose
#:   statement moved;
#: - ``timeout``: a unit whose statement's rows had begun to move: the unit is rolled back;
#: - ``aborted``: a statement inside the node's transaction: what it did stays in the transaction, which the door
#:   counts aborted;
#: - ``unknown``: a unit whose COMMIT was already sent: its outcome is not known, as a commit's timeout answers;
#: - ``passed``: rows a MOVE (or the rows before a FETCH ABSOLUTE or RELATIVE) passed over that the pool could not
#:   take in time: nothing of them is kept, so the node's transaction is never aborted for it;
#: - ``cursor``: a door cursor's FETCH the pool could not take in time: the memory refusal, never a cursor failure.
#:   The cursor cannot stay open for a retry of the fetch: the database moved it past the rows the pool could
#:   not take (a FETCH is answered whole, and the gate keeps none of a cut one), and the door's cursor cannot go back
#:   to them (it is not declared SCROLL; a re-DECLARE in a new transaction would read another snapshot, in another
#:   order). So it is closed, and the words say to open it again; ``cursor_gone`` (not ``busy``: a retry of the same
#:   fetch fails);
#: - ``reply``: a read's result kept as JSON larger than its gate reserved for it, whose rest the pool could not take
#:   before the reply was handed over: nothing returned, ``busy``;
#: - ``reply_ran``: the same for a statement that ran (a unit's RETURNING rows): nothing returned, and the words say
#:   what it changed stands (``overflow``, the kind of a result not returned).
_MEMORY_REFUSALS: Dict[str, Tuple[str, bool, str]] = {
    'busy': (
        KIND_BUSY,
        False,
        ", so this statement's rows could not be taken within RR_DOORS_POOL_WAIT seconds: nothing the node can see "
        'changed. Try again.',
    ),
    'timeout': (
        KIND_TIMEOUT,
        True,
        " while this statement's rows were arriving, so the rest could not be taken within RR_DOORS_POOL_WAIT "
        'seconds; nothing of it was committed. Try again.',
    ),
    'aborted': (
        KIND_ABORTED,
        True,
        ", so this statement's rows could not be taken within RR_DOORS_POOL_WAIT seconds, which aborted the "
        'transaction open on this handle: nothing more runs in it. Roll it back, then begin again.',
    ),
    'unknown': (
        KIND_TIMEOUT,
        True,
        ", so this statement's rows could not be taken within RR_DOORS_POOL_WAIT seconds after its commit was sent: "
        'whether the commit was applied is not known; check what is in the database before repeating its work.',
    ),
    'passed': (
        KIND_TIMEOUT,
        True,
        ', so the rows this statement passed over could not be read within RR_DOORS_POOL_WAIT seconds. The '
        'transaction open on this handle, if any, is not affected.',
    ),
    'cursor': (
        KIND_CURSOR_GONE,
        False,
        ", so this cursor's next rows could not be taken within RR_DOORS_POOL_WAIT seconds. This is temporary: open "
        'the cursor again (it reads from the first row) and ask again. It was closed because the database had already '
        'moved it past those rows, which a cursor cannot go back to; the rows already returned are whole, and nothing '
        'in the database changed.',
    ),
    'reply': (
        KIND_BUSY,
        False,
        ', so this result could not be held until it was sent: none of it was returned, and nothing the '
        'node can see changed. Try again.',
    ),
    'reply_ran': (
        KIND_OVERFLOW,
        False,
        ", so this statement's result could not be held until it was sent: none of it was returned. The statement "
        'itself ran, and what it changed stands as it left it: check the database before repeating its work.',
    ),
}


def _memory_words(refusal: str, limit: Optional[str] = None) -> str:
    """
    A memory refusal's sentence (:data:`_MEMORY_REFUSALS`), naming the limit that held it.

    Args:
        refusal: ``busy``, ``timeout``, ``aborted``, ``unknown``, ``passed``, ``cursor``, ``reply`` or ``reply_ran``.
        limit: One of :data:`~.memory.LIMITS` (the gate's, :func:`~.memory.gate_limit`); None is the pool's.

    Returns:
        The sentence: never a number, another org or another person.
    """
    if limit == LIMIT_OVERSIZE:
        return short_of(limit, 'database') + _OVERSIZE_TAILS.get(refusal, _OVERSIZE_TAILS['busy'])
    _, past, tail = _MEMORY_REFUSALS[refusal]
    return short_of(limit, 'database', past=past) + tail


#: What a refusal for a value too large for one reply says after its head (memory.LIMIT_OVERSIZE), by where the
#: node stands: never "try again" (no wait could serve it), and how to read it instead.
_OVERSIZE_TAILS: Dict[str, str] = {
    'busy': ': read its large values in parts (a cursor, or substring() of the column), or select fewer columns. '
    'Nothing the node can see changed.',
    'timeout': ': read its large values in parts (a cursor, or substring() of the column), or select fewer columns. '
    'Nothing of it was committed.',
    'aborted': ', which aborted the transaction open on this handle: roll it back, then read its large values in parts '
    '(a cursor, or substring() of the column), or select fewer columns.',
    'unknown': ' after its commit was sent: whether the commit was applied is not known; check what is in the database '
    'before repeating its work, and read its large values in parts.',
    'passed': '. The transaction open on this handle, if any, is not affected.',
    'cursor': ': the cursor was closed, since the database had moved it past that row. Open it again and read the large '
    'values in parts (substring() of the column), or select fewer columns.',
}


def _memory_failure(refusal: str, limit: Optional[str] = None) -> DoorMemoryFailure:
    """A memory refusal (class ``memory``) of its kind, in :func:`_memory_words`."""
    return DoorMemoryFailure(_MEMORY_REFUSALS[refusal][0], _memory_words(refusal, limit))


#: What a statement cancelled at its timeout answers when its operation had waited for the byte pool (``memory``
#: rule 3): the wait used its time, so it is a memory refusal (class ``memory``), never the timeout's bare words. Its
#: kind stays the timeout's; after the words of the limit that held the wait and of the timeout, by where the node
#: stands, as the timeout's own words would say it:
#:
#: - ``timeout``: a unit (rolled back) or the door's own read: nothing of it was committed;
#: - ``aborted``: a statement inside the node's transaction: the transaction is aborted;
#: - ``unknown``: a unit whose COMMIT was already sent: its outcome is not known;
#: - ``cursor``: a door cursor's FETCH: the cursor was closed, and is opened again to read on.
_WAITED_TAILS: Dict[str, str] = {
    'timeout': '; nothing of it was committed. Try again.',
    'aborted': ', which aborted the transaction open on this handle: nothing more runs in it. Roll it back, then begin '
    'again.',
    'unknown': ' after its commit was sent: whether the commit was applied is not known; check what is in the database '
    'before repeating its work.',
    'cursor': '. The cursor was closed: open it again (it reads from the first row) and ask again. The rows already '
    'returned are whole, and nothing in the database changed.',
}


def _waited_words(refusal: str, limit: Optional[str], seconds: float, ceiling: Optional[float]) -> str:
    """
    A timeout of an operation that waited for the byte pool, in words naming the limit that held the wait (rule 3).

    Args:
        refusal: ``timeout``, ``aborted``, ``unknown`` or ``cursor`` (:data:`_WAITED_TAILS`).
        limit: The limit that held the wait (``Gate.wait_limit``); None is the pool's.
        seconds: The statement's timeout.
        ceiling: The door's ceiling for it, or None where it has none (a write).

    Returns:
        The sentence: never a number of another org's or person's.
    """
    return (
        f"{short_of(limit, 'database', past=True)}, and the time this statement's rows waited for it (at most "
        f'RR_DOORS_POOL_WAIT seconds in all) ran the statement past its {seconds:g} s timeout, so it was '
        f'cancelled{_ceiling_words(ceiling)}{_WAITED_TAILS[refusal]}'
    )


_GATE_GONE = (
    'The connection to the database was lost on this server (its gate closed), so the statement was not sent, and '
    'a transaction open on this handle ended with it. The server opens a new connection on the next try.'
)


def _cursor_expired() -> str:
    """The words for a cursor past its life bound, naming the bound and its value."""
    return (
        f'This cursor was open longer than its bound of {MAX_CURSOR_SECONDS:g} s (MAX_CURSOR_SECONDS) and was '
        'closed. Open a new one to read on.'
    )


def _ceiling_words(ceiling: Optional[float]) -> str:
    """The door's ceiling on a timeout, in words, or nothing where it has none (a write, ``WRITE_DEADLINE``)."""
    return '' if ceiling is None else f' (this door allows at most {ceiling:g} s)'


def _timeout_words(seconds: float, ceiling: Optional[float]) -> str:
    """A cancelled statement, naming the timeout it ran into and the door's ceiling for it, where it has one."""
    return f'The statement ran longer than its {seconds:g} s timeout and was cancelled{_ceiling_words(ceiling)}.'


#: A statement cancelled by a close of its handle or the end of its call, not by its own time.
_CANCELLED = (
    'The statement was cancelled before its own timeout, because its handle was closed or its call ended (not for '
    'its time)'
)


def _cancelled_words(failure: DoorQueryFailure, closed: bool) -> DoorQueryFailure:
    """
    A cancel's failure in words that say what happened: the timeout's sentence only for a real deadline.

    Args:
        failure: The operation's failure.
        closed: Whether its cancel was a close's or a binding's end (:meth:`DatabaseBackend.cancel`), not the
            watchdog's at the deadline.

    Returns:
        ``failure`` itself, or the same kind in the cancel's own words.
    """
    if (
        not closed
        or failure.kind not in (KIND_TIMEOUT, KIND_ABORTED)
        or 'timeout and was cancelled' not in str(failure)
    ):
        return failure
    if failure.kind == KIND_ABORTED:
        return DoorQueryFailure(
            KIND_ABORTED,
            f'{_CANCELLED}, which aborted the transaction open on this handle: nothing more runs in it. Roll it '
            'back, then begin again.',
        )
    return DoorQueryFailure(KIND_TIMEOUT, f'{_CANCELLED}.')


def _aborted_by_timeout(seconds: float, ceiling: Optional[float] = MAX_EXECUTE_TIMEOUT) -> str:
    """A statement of the node's transaction cancelled at its timeout: the transaction is aborted."""
    return (
        f'The statement ran longer than its {seconds:g} s timeout and was cancelled{_ceiling_words(ceiling)}, '
        'which aborted the transaction open on this handle: nothing more runs in it. Roll it back, then begin again.'
    )


_SQLITE_FAILURE_ENDED_TRANSACTION = (
    'The statement failed and SQLite rolled back the whole transaction open on this handle. Work sent in it may be '
    'in the database already if it committed by itself: check before repeating it, then begin again.'
)


def _not_a_cursor_query(exc: BaseException) -> DoorQueryFailure:
    """
    A statement ``DECLARE ... CURSOR FOR`` refused: the rule, then the database's own words.

    A ``query`` failure, as the database's refusal of a statement is: a
    query's own syntax error carries the same SQLSTATE, and a node (a model's
    SQL among them) reads it as the database's answer to its statement.
    """
    return DoorQueryFailure(
        KIND_QUERY,
        'This door reads every statement whose rows it returns through a server-side cursor (DECLARE ... CURSOR '
        'FOR), and the database would not open one on this statement: a read, a cursor and a query sent to '
        'execute take a query (SELECT, VALUES, TABLE, WITH ... SELECT, a query in parentheses), and EXECUTE of a '
        f'prepared statement is no query. The database said: {format_db_error(exc)}',
    )


def _too_many_rows(max_rows: int) -> DoorQueryFailure:
    """The overflow of a result past its row cap."""
    return DoorQueryFailure(
        KIND_OVERFLOW,
        f'The result holds more than {max_rows} rows (maxRows), so none were returned: ask for fewer rows, or '
        f'raise maxRows (at most {MAX_ROWS}).',
    )


def _too_many_bytes() -> DoorQueryFailure:
    """The overflow of a result past the byte cap."""
    return DoorQueryFailure(
        KIND_OVERFLOW,
        f'The result is larger than {MAX_RESULT_BYTES // (1024 * 1024)} MiB, so none of it was returned: select '
        'fewer rows or columns.',
    )


def _cursor_moved(failure: DoorQueryFailure, name: str, moved: int) -> DoorQueryFailure:
    """
    A refused FETCH of a cursor read as written: its words, then that the cursor moved all the same.

    PostgreSQL moved the cursor over the rows the FETCH read whatever the
    door made of them, so the node is told where it stands.
    """
    rows = 'row' if moved == 1 else 'rows'
    return failure.reworded(
        f'{failure} The cursor "{name}" moved {moved} {rows} all the same: it stands after them, and they were not '
        'returned.'
    )


def _json_too_large(family: str) -> DoorQueryFailure:
    """
    The overflow of a json or jsonb value the door cannot write as it streams and will not parse whole.

    A value its streaming writer does not take as it stands is psycopg2's
    caster's: ``json.loads`` of the whole text, whose objects cost many times
    the text. The writer takes every value PostgreSQL's json and jsonb output
    can give (a key given twice and a number of any length included), so only
    text that is no JSON reaches the caster. Up to :data:`CASTER_TEXT_MAX`
    that is bounded; past it, this.
    """
    return DoorQueryFailure(
        KIND_OVERFLOW,
        f'A {family} value larger than {CASTER_TEXT_MAX // (1024 * 1024)} MiB is not JSON the door can write as '
        'it reads it: the door does not parse a value that large whole, so none of the result was returned. Select '
        'it as text (::text), or select less of it.',
    )


def _json_integer_digits(whole: Any) -> None:
    """
    Refuse a json whole number of more digits than the node's json reads (Python's integer-digit limit).

    The node reads a reply with ``json.loads``, which refuses such an integer
    (``sys.get_int_max_str_digits``): in a reply it would leave the whole
    frame unread, and the connection it came on dropped under every request
    on it. So the value fails its own call, as a query failure.

    Args:
        whole: The number's text, a sign and its digits (a str, or bytes).

    Raises:
        DoorQueryFailure: More digits than the limit (none when the limit is 0, off).
    """
    limit = sys.get_int_max_str_digits()
    sign = '-' if whole.__class__ is str else b'-'
    if limit and len(whole) - whole.startswith(sign) > limit:
        raise DoorQueryFailure(
            KIND_QUERY,
            f'A json or jsonb value holds an integer of more than {limit} digits, which the node cannot read, so '
            'none of the result was returned. Select it as text (::text), or select less of it.',
        )


def _schema_too_large() -> DoorQueryFailure:
    """The overflow of a schema reflection past the byte cap."""
    return DoorQueryFailure(
        KIND_OVERFLOW,
        f'The schema is larger than {MAX_RESULT_BYTES // (1024 * 1024)} MiB (MAX_RESULT_BYTES), so none of it was '
        'returned.',
    )


def _schema_too_slow() -> DoorQueryFailure:
    """A schema reflection past its overall bound."""
    return DoorQueryFailure(
        KIND_TIMEOUT,
        f'Reading the schema took longer than its {SCHEMA_TOTAL_SECONDS:g} s bound (SCHEMA_TOTAL_SECONDS) and was '
        'stopped; none of it was returned.',
    )


# ==== R10's errors, by kind ==================================================

#: R10's exceptions and the kind each travels as; AbortedCommitError first, since it is both of the next two.
_R10_KINDS: Tuple[Tuple[type, str], ...] = (
    (AbortedCommitError, KIND_ABORTED_COMMIT),
    (GeneratedQueryInTransactionError, KIND_GENERATED_IN_TRANSACTION),
    (TransactionAbortedError, KIND_ABORTED),
    (TransactionLostError, KIND_LOST),
    (NoTransactionOpenError, KIND_NO_TRANSACTION),
    (TransactionNotCommittedError, KIND_NOT_COMMITTED),
)


def _is_db_failure(exc: BaseException) -> bool:
    """Whether ``exc`` is the database's (a SQLAlchemy error, or a driver error carrying ``.orig``)."""
    return isinstance(exc, SQLAlchemyError) or getattr(exc, 'orig', None) is not None


def _pg_code(exc: BaseException) -> Optional[str]:
    """The SQLSTATE psycopg2 put on the driver error under ``exc``, if any."""
    return getattr(getattr(exc, 'orig', None), 'pgcode', None)


def _door_failure(
    exc: BaseException, *, timed_out: bool, timeout: Tuple[float, Optional[float]] = (0.0, 0.0)
) -> Optional[DoorQueryFailure]:
    """
    Name a failure for the wire: R10's errors by kind, a database error as ``timeout`` or ``query``.

    Args:
        exc: What the operation raised.
        timed_out: Whether the operation's deadline stopped it (SQLite's
            progress handler); PostgreSQL's cancellation is read from ``exc``.
        timeout: The operation's timeout and the door's ceiling for it, in
            seconds, which a timeout's words name.

    Returns:
        The failure to raise, or None for anything else (a ``ValueError`` is a
        refusal; anything more is the listener's).
    """
    # Step 1: R10's own errors carry fixed sentences with no statement in them
    for cls, kind in _R10_KINDS:
        if isinstance(exc, cls):
            message = GENERATED_QUERY_IN_TRANSACTION if kind == KIND_GENERATED_IN_TRANSACTION else str(exc)
            return DoorQueryFailure(kind, message)
    # Step 2: the database's: a cancelled statement is a timeout, a connection gone is lost (in the door's words,
    # never the driver's or SQLAlchemy's), anything else in the driver's words, stripped
    if _is_db_failure(exc):
        if timed_out or _pg_code(exc) == _PG_QUERY_CANCELED:
            return DoorQueryFailure(KIND_TIMEOUT, _timeout_words(*timeout))
        if _connection_gone(exc):
            return DoorQueryFailure(KIND_LOST, _CONNECTION_GONE)
        return DoorQueryFailure(KIND_QUERY, format_db_error(exc))
    return None


#: A failure whose connection is gone (the database server closed it, a restart, the gate ended its session): the
#: transaction open on the handle ended with it. The words for every operation, a rollback's among them.
#: A begin, unit or read whose connection waited in the transaction pooler for one of the database's server
#: connections until the pooler's query_wait_timeout ended it (the gate saw PgBouncer's error, pg_gate.
#: POOLER_WAIT_ENDED): nothing of it ran, so busy, in words naming the limit, never lost.
_POOLER_FULL = (
    "This database's transactions were all in use (at most {limit} at once, MAX_OPEN_TRANSACTIONS: the pooler's "
    "server connections per database), and none came free within the pooler's wait (query_wait_timeout): nothing "
    'was begun or run. Try again once another transaction on this database has ended.'
)

_CONNECTION_GONE = (
    'The connection to the database was lost (the database server or this server closed it), so a transaction open '
    'on this handle ended with it and was rolled back; if it was lost while a COMMIT was being answered, whether '
    'that commit applied is not known. The server opens a new connection on the next try.'
)


def _connection_gone(exc: BaseException) -> bool:
    """
    Whether a database failure is its connection going, never the statement's own error.

    SQLAlchemy marks a disconnect it saw (``connection_invalidated``) and
    refuses a connection whose invalid transaction was not rolled back
    (``PendingRollbackError``: "Can't reconnect until invalid transaction is
    rolled back"); psycopg2 raises ``OperationalError`` / ``InterfaceError``
    with no SQLSTATE when the server closed the connection (an error the
    server reports always carries one).

    Args:
        exc: The failure.

    Returns:
        True when the connection is gone.
    """
    from sqlalchemy.exc import PendingRollbackError

    if isinstance(exc, PendingRollbackError) or getattr(exc, 'connection_invalidated', False):
        return True
    orig = getattr(exc, 'orig', None)
    if orig is None:
        return False
    import psycopg2

    return isinstance(orig, (psycopg2.OperationalError, psycopg2.InterfaceError)) and not getattr(orig, 'pgcode', None)


# ==== The open-transaction slots (C13), per binding ==========================
#
# Keyed by ``Target.slot_key``: the binding a handle works for, the target's key only for a
# backend built with no binding.

_slots_lock = threading.Lock()
_open_transactions: Dict[str, int] = {}


def take_transaction_slot(key: str) -> None:
    """
    Take one of a binding's open-transaction slots, or answer ``busy``.

    Args:
        key: The slots' key (``Target.slot_key``).

    Raises:
        DoorQueryFailure: ``busy``, in words naming :data:`MAX_OPEN_TRANSACTIONS`: all are taken, nothing was
            begun, and nothing about the binding's open transactions changed (retryable, never a refusal).
    """
    if not _take_slot(key):
        raise DoorQueryFailure(KIND_BUSY, _TRANSACTIONS_BUSY.format(limit=MAX_OPEN_TRANSACTIONS))


def _take_slot(key: str) -> bool:
    """Take one of a key's transaction slots; False when all are taken."""
    with _slots_lock:
        held = _open_transactions.get(key, 0)
        if held >= MAX_OPEN_TRANSACTIONS:
            return False
        _open_transactions[key] = held + 1
        return True


def _give_slot(key: str) -> None:
    """Give a key's transaction slot back."""
    with _slots_lock:
        held = _open_transactions.get(key, 0) - 1
        if held > 0:
            _open_transactions[key] = held
        else:
            _open_transactions.pop(key, None)


# ==== The schema cache (§7.2) ================================================
#
# One entry per target, shared by every handle in the process. A drop gives the
# target a new generation, so a reflection that started before the drop (another
# handle's, on another worker) does not store the schema the drop retired.
#
# Bounded in bytes (SCHEMA_CACHE_BYTES, SCHEMA_ENTRY_BYTES): entries are kept in
# the order they were stored, which with one TTL is the order they expire, so a
# store sweeps the expired ones from the front and drops the oldest past the cap.
# A target's generation is forgotten once no entry holds it and no reflection
# can still be running from before its drop; a forgotten target then reads the
# floor, which moves on at each forgetting, so a reflection holding any older
# generation still stores nothing.

_schema_lock = threading.Lock()
# Each entry: when it expires, the reflection, and what it holds (_held_bytes)
_schema_entries: 'OrderedDict[str, Tuple[float, Dict[str, Dict[str, Any]], int]]' = OrderedDict()
_schema_generations: Dict[str, int] = {}
# When each target's generation was last given (_clock), to forget it once no reflection from before can run
_schema_dropped: Dict[str, float] = {}
# Bytes the entries hold, and the generation a target without one of its own reads
_schema_state = {'bytes': 0, 'floor': 0}
# Every generation given is new: a forgotten target never meets an older one again
_schema_sequence = itertools.count(1)


def _clock() -> float:
    """The cache's clock (monotonic seconds)."""
    return time.monotonic()


def _held_bytes(value: Any, stop: int) -> int:
    """
    What a reflection holds as Python objects, counted with ``sys.getsizeof`` and no copy; stops once past ``stop``.

    Every container, key and value is counted, the shared ones (a dict's
    interned keys, True and False) too, which errs high.

    Args:
        value: The reflection (:func:`_reflect`).
        stop: The count past which the walk ends (the answer is then only known to be over it).

    Returns:
        Bytes, at most a little past ``stop``.
    """
    total = 0
    stack = [value]
    while stack:
        item = stack.pop()
        total += sys.getsizeof(item)
        if total > stop:
            break
        if isinstance(item, dict):
            stack.extend(item.keys())
            stack.extend(item.values())
        elif isinstance(item, (list, tuple)):
            stack.extend(item)
    return total


def _schema_forget(key: str) -> None:
    """Drop a target's entry and its bytes; the caller holds :data:`_schema_lock`."""
    entry = _schema_entries.pop(key, None)
    if entry is not None:
        _schema_state['bytes'] -= entry[2]


def _schema_sweep(now: float) -> None:
    """
    Drop the expired entries, and forget the generations nothing can still need; the caller holds the lock.

    A generation given at least :data:`SCHEMA_TOTAL_SECONDS` ago, whose
    target has no entry, guards no reflection that started before it was
    given (one ends at that bound). Forgetting one moves the floor on, so
    any reflection still holding an older value, or the floor itself, is
    not stored either (at worst one reflection running then is answered and
    not cached).
    """
    while _schema_entries:
        key, (expires, _, _) = next(iter(_schema_entries.items()))
        if expires > now:
            break
        _schema_forget(key)
    old = [
        key for key, at in _schema_dropped.items() if now - at >= SCHEMA_TOTAL_SECONDS and key not in _schema_entries
    ]
    for key in old:
        del _schema_dropped[key]
        _schema_generations.pop(key, None)
    if old:
        _schema_state['floor'] = next(_schema_sequence)


def _schema_lookup(key: str) -> Tuple[Optional[Dict[str, Dict[str, Any]]], int]:
    """
    Return a target's cached schema while it is fresh, and the target's generation.

    Args:
        key: The target's key.

    Returns:
        The cached reflection (:func:`_reflect`; None when absent or stale) and the generation a store must match.
    """
    with _schema_lock:
        entry = _schema_entries.get(key)
        generation = _schema_generations.get(key, _schema_state['floor'])
        if entry is not None and entry[0] > _clock():
            return entry[1], generation
        _schema_forget(key)
        return None, generation


def _schema_store(key: str, generation: int, tables: Dict[str, Dict[str, Any]]) -> None:
    """
    Cache a target's schema, unless it was dropped since the reflection began (``generation``).

    Expired entries are swept first. A reflection holding more than
    :data:`SCHEMA_ENTRY_BYTES` is not kept (its next read reflects again);
    otherwise the oldest entries go until the cache holds at most
    :data:`SCHEMA_CACHE_BYTES`.
    """
    size = _held_bytes(tables, SCHEMA_ENTRY_BYTES)
    with _schema_lock:
        if _schema_generations.get(key, _schema_state['floor']) != generation:
            return
        _schema_forget(key)
        now = _clock()
        _schema_sweep(now)
        if size > SCHEMA_ENTRY_BYTES:
            return
        _schema_entries[key] = (now + SCHEMA_TTL, tables, size)
        _schema_state['bytes'] += size
        while _schema_state['bytes'] > SCHEMA_CACHE_BYTES:
            _, (_, _, dropped) = _schema_entries.popitem(last=False)
            _schema_state['bytes'] -= dropped


def _schema_drop(key: str) -> None:
    """Drop a target's cached schema, and any reflection of it still running."""
    with _schema_lock:
        _schema_forget(key)
        _schema_generations[key] = next(_schema_sequence)
        _schema_dropped[key] = _clock()


def _schema_held() -> Tuple[int, int]:
    """The schema cache's entries and the bytes they hold, now."""
    with _schema_lock:
        return len(_schema_entries), _schema_state['bytes']


def _monotonic() -> float:
    """The clock a schema reflection's overall deadline is read on (monotonic seconds)."""
    return time.monotonic()


def _reflect(conn: Connection, deadline: float, limit: Callable[[float], None]) -> Dict[str, Dict[str, Any]]:
    """
    Reflect every table the connection's user sees, as the ``schema`` reply carries it, within its bounds.

    The tables ``_getDatabaseSchema`` walks (the inspector's default schema),
    with what it reads of each: the columns (here also whether each takes
    NULL), the primary key's columns and the foreign keys. The reflection as
    a whole stops at ``deadline`` (:data:`SCHEMA_TOTAL_SECONDS` from its
    start) and at :data:`MAX_RESULT_BYTES`.

    Args:
        conn: The handle's connection.
        deadline: When the whole reflection must end (:func:`_monotonic`).
        limit: Bounds the catalog queries that follow to the seconds left
            (PostgreSQL's ``SET LOCAL statement_timeout``; nothing on SQLite,
            whose progress handler holds the whole block).

    Returns:
        ``{'tables': {table: [{name, type, nullable}]}, 'primary_key': {table: [column]},
        'foreign_keys': {table: [{columns, referred_table, referred_columns}]}}``: every
        table is a key of all three maps.

    Raises:
        DoorQueryFailure: ``timeout`` past the deadline, ``overflow`` past the byte cap, each naming its bound.
    """

    def time_left() -> float:
        # The seconds left of the whole reflection; none left ends it, naming its bound
        left = deadline - _monotonic()
        if left <= 0:
            raise _schema_too_slow()
        limit(left)
        return left

    time_left()
    inspector = inspect(conn)
    tables: Dict[str, List[Dict[str, Any]]] = {}
    primary_key: Dict[str, List[str]] = {}
    foreign_keys: Dict[str, List[Dict[str, Any]]] = {}
    size = 0
    for table in inspector.get_table_names():
        # Step 1: the time left bounds this table's catalog queries
        time_left()
        # Step 2: the columns, each its name, its SQL type as text and whether it takes NULL
        columns = []
        for column in inspector.get_columns(table):
            try:
                sql_type = str(column['type'])
            except Exception as caught:
                # A type the dialect cannot write back as SQL still has a column
                forget_frames(caught)
                sql_type = 'UNKNOWN'
            columns.append({'name': column['name'], 'type': sql_type, 'nullable': bool(column.get('nullable', True))})
        tables[table] = columns
        # Step 3: the primary key's columns and the foreign keys, read and named as _getDatabaseSchema does
        pk = inspector.get_pk_constraint(table)
        primary_key[table] = list(pk.get('constrained_columns') or []) if pk else []
        foreign_keys[table] = [
            {
                'columns': list(fk['constrained_columns']),
                'referred_table': fk['referred_table'],
                'referred_columns': list(fk['referred_columns']),
            }
            for fk in inspector.get_foreign_keys(table)
        ]
        # Step 4: the reply's size so far, table by table, within the byte cap
        size += _json_size([table, columns, primary_key[table], foreign_keys[table]])
        if size > MAX_RESULT_BYTES:
            raise _schema_too_large()
    return {'tables': tables, 'primary_key': primary_key, 'foreign_keys': foreign_keys}


def _pick_tables(reflection: Dict[str, Dict[str, Any]], names: Optional[List[str]]) -> Dict[str, Dict[str, Any]]:
    """
    The ``schema`` reply for the tables asked for (all when ``names`` is None), copied.

    A name the database lacks is left out of all three maps.
    """
    tables = reflection['tables']
    chosen = list(tables) if names is None else [name for name in names if name in tables]
    return {
        'tables': {name: [dict(column) for column in tables[name]] for name in chosen},
        'primary_key': {name: list(reflection['primary_key'][name]) for name in chosen},
        'foreign_keys': {
            name: [
                {
                    'columns': list(fk['columns']),
                    'referred_table': fk['referred_table'],
                    'referred_columns': list(fk['referred_columns']),
                }
                for fk in reflection['foreign_keys'][name]
            ]
            for name in chosen
        },
    }


# ==== Statements ==============================================================


def _starts_with_ddl(sql: str) -> bool:
    """
    Whether the statement's first word, after whitespace and comments, is ``CREATE``, ``ALTER`` or ``DROP``.

    A cache rule, not a security check (§7.2): it only decides when the schema cache is dropped.

    Args:
        sql: The statement.

    Returns:
        True for DDL that changes what the schema reflects.
    """
    return first_keyword(sql) in _DDL_WORDS


def _leaves_session_objects(statement: Statement) -> bool:
    """
    Whether a node statement, by its own words, can leave a session object past its unit's COMMIT.

    A ``DECLARE ... WITH HOLD`` (a DECLARE the door cannot read counts too),
    a ``CREATE`` naming ``TEMP`` or ``TEMPORARY`` in its first words, a
    ``PREPARE`` and a ``LISTEN``. Such a unit sends :data:`SESSION_CLEAR`
    once more before its COMMIT (one more round trip), so a held cursor is
    never materialised and a temporary table does not sit on the pooled
    server connection; any other unit sends nothing more, and what a function
    or a DO block left is cleared at the start of the next unit on that
    server connection, before anyone's statement.

    Args:
        statement: The node's statement, run as a unit of its own.

    Returns:
        True when the unit's COMMIT should be preceded by the clear.
    """
    first = statement.first_keyword
    if first in ('prepare', 'listen'):
        return True
    if first == 'declare':
        declared = declare_plan(statement)
        return declared is None or declared.hold
    if first == 'create':
        return any(word in ('temp', 'temporary') for word in statement.words(5)[1:])
    return False


#: The longest ``statement_timeout`` PostgreSQL takes, in milliseconds (an int GUC: INT_MAX); a write's own timeout
#: past it (WRITE_DEADLINE None holds it to nothing of the door's) is sent as this, about 24.8 days.
_PG_MAX_TIMEOUT_MS = 2_147_483_647


def _pg_timeout_statement(timeout: float) -> str:
    """PostgreSQL's time limit for the statements of the current transaction (``SET LOCAL`` only, for PgBouncer)."""
    return f'SET LOCAL statement_timeout = {min(_PG_MAX_TIMEOUT_MS, max(1, int(timeout * 1000)))}'


def _pg_idle_statement(seconds: float) -> str:
    """
    How long a door cursor's read-only transaction may sit idle, ``SET LOCAL`` (its life: :data:`MAX_CURSOR_SECONDS`).

    Past it PostgreSQL ends the session (``idle_in_transaction_session_timeout``),
    so a cursor no fetch or close ever reaches again still ends at its
    life's end, :data:`~ai.egress.doors.backend.MAX_CURSOR_SECONDS` from its open.
    """
    return f'SET LOCAL idle_in_transaction_session_timeout = {min(_PG_MAX_TIMEOUT_MS, max(1, int(seconds * 1000)))}'


def _pg_client_check_statement() -> str:
    """
    How often the server checks its client is still there while a statement runs, ``SET LOCAL`` (PostgreSQL 14+).

    So a statement whose client the door cut off (the watchdog's or a
    close's socket shut, after the gate's cancel did not land) is ended by
    the server within :data:`CLIENT_CHECK_INTERVAL`, never run to its end.
    Sent only where the server takes it
    (:meth:`DatabaseBackend._checks_client`).
    """
    return f'SET LOCAL client_connection_check_interval = {int(CLIENT_CHECK_INTERVAL)}'


def _pg_bounds(timeout: float, check: bool = False, version: int = 0) -> str:
    """
    The door's bounds for what follows in the current PostgreSQL transaction, as one ``SET LOCAL`` chain.

    How the text is read and the memory settings put back (:data:`_PG_PINNED`), then the time limit, and,
    with ``check``, the client check (:func:`_pg_client_check_statement`).
    The door's own statements, never the node's, so one round trip carries
    them all.
    """
    bounds = f'{_pg_pins(version)}; {_pg_timeout_statement(timeout)}'
    return f'{bounds}; {_pg_client_check_statement()}' if check else bounds


def _pg_joined_read_only_statements(timeout: float, check: bool = False, version: int = 0) -> List[str]:
    """
    PostgreSQL's statements that make a savepoint in the caller's transaction read-only, bounded and time-limited.

    All ``SET LOCAL``: the savepoint's rollback undoes them, so the caller's
    transaction is read-write and unlimited again afterwards.
    """
    return [f'SET LOCAL transaction_read_only = on; {_pg_bounds(timeout, check, version)}']


def _holds_object(value: Any) -> bool:
    """
    Whether a bound value is, or holds in a list at any depth, an object (a dict), without recursion.

    Args:
        value: One decoded bound value.

    Returns:
        True when an object is in it.
    """
    stack = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            return True
        if isinstance(current, list):
            stack.extend(item for item in current if isinstance(item, (dict, list)))
    return False


def _opening_values(dbapi_connection: Any) -> Dict[str, Optional[str]]:
    """
    The pooler-tracked settings a new psycopg2 connection opened with, as libpq heard them (no round trip).

    Args:
        dbapi_connection: The psycopg2 connection, just connected.

    Returns:
        Each of :data:`~ai.common.database.statements.POOLER_TRACKED` by name; None where libpq heard none.
    """
    values: Dict[str, Optional[str]] = {}
    for name in POOLER_TRACKED:
        try:
            values[name] = dbapi_connection.get_parameter_status(name)
        except Exception as caught:
            forget_frames(caught)
            values[name] = None
    return values


def _pg_session_reset(
    conn: Any, values: Optional[Dict[str, Optional[str]]] = None, modes: Optional[TransactionModes] = None
) -> str:
    """
    The session reset for ``conn`` (:func:`~ai.common.database.statements.session_reset`).

    The transaction's isolation and DEFERRABLE first, then the RESETs, then
    the pooler-tracked settings set back to ``values``: the ones the door's
    connection opened with (:meth:`DatabaseBackend._session_reset`), so a
    node's session SET of TimeZone or application_name lasts one unit, as
    every other setting does. Read from the driver, no round trip.

    Args:
        conn: The SQLAlchemy connection.
        values: The tracked settings' values to set back; None: what libpq holds now (a connection whose opening
            values were never read, or none with psycopg2 under it: nothing set back).
        modes: The node's transaction modes (begin's); None for the door's own READ COMMITTED.

    Returns:
        The ``;``-chain.
    """
    if values is not None:
        return session_reset(values.get, modes)
    try:
        status = conn.connection.dbapi_connection.get_parameter_status
    except Exception as caught:
        forget_frames(caught)
        status = None
    return session_reset(status, modes)


#: Between the session reset and clear and the node's own statement (a read's, a unit's, a begun transaction's): the
#: reset and the clear commit, so a rollback never undoes them (a leaked default isolation, a temporary table or a
#: LISTEN would be back after every read until a unit committed on that server connection), and ``UNLISTEN *``, which
#: takes effect only at its transaction's commit, has taken effect before the node's first statement. The
#: node's statement runs in a transaction of its own that begins here. In the one message: no round trip more.
#: psycopg2 still holds a transaction open, and one is.
_PG_RECOMMIT = 'COMMIT; BEGIN'

#: A read's own transaction, stated whatever the session's defaults: its first statement.
_PG_READ_ONLY_TRANSACTION = 'SET TRANSACTION ISOLATION LEVEL READ COMMITTED, READ ONLY, NOT DEFERRABLE'


def _pg_read_only_statements(
    timeout: float, check: bool = False, reset: Optional[str] = None, version: int = 0
) -> List[str]:
    """
    PostgreSQL's statements that open a read's own READ ONLY transaction with its bounds and time limit.

    One message, in two transactions: first, in the
    transaction psycopg2's BEGIN opened, the session reset (``reset``,
    :func:`_pg_session_reset`: the isolation stated, RESET ALL, the tracked
    settings set back) and :data:`SESSION_CLEAR`, committed
    (:data:`_PG_RECOMMIT`) so the read's rollback cannot undo them; then the
    read's own transaction, its first statement
    :data:`_PG_READ_ONLY_TRANSACTION` (READ COMMITTED, READ ONLY, NOT
    DEFERRABLE, whatever the role's defaults), then :func:`_pg_bounds`. The
    read's settings end with its rollback.

    Args:
        timeout: The read's time limit, in seconds.
        check: Whether the server takes the client check.
        reset: The connection's session reset; None: the reset with nothing set back.

    Returns:
        The one message.
    """
    reset = reset or session_reset()
    bounds = _pg_bounds(timeout, check, version)
    return [f'{reset}; {SESSION_CLEAR}; {_PG_RECOMMIT}; {_PG_READ_ONLY_TRANSACTION}; {bounds}']


def _read_only_statements(
    timeout: float, check: bool = False, reset_of: Optional[Callable[[Connection], str]] = None
) -> Dict[str, Callable[[Connection, int], Tuple[List[str], List[str]]]]:
    """
    The ``statements`` the door hands ``read_only_connection``, per dialect.

    PostgreSQL's carry the read's exact timeout (the helper passes whole
    seconds, so a 0.5 s read would otherwise get no limit at all) and, with
    ``check``, the client check; SQLite's are R10's
    ``sqlite_read_only_statements`` (its deadline is the door's progress
    handler).

    Args:
        timeout: The read's time limit, in seconds.
        check: Whether the server takes the client check (:meth:`DatabaseBackend._checks_client`).
        reset_of: The connection's session reset (:meth:`DatabaseBackend._session_reset`); None:
            :func:`_pg_session_reset` with what libpq holds.

    Returns:
        The helper per dialect name.
    """

    def postgres(conn: Connection, whole_seconds: int) -> Tuple[List[str], List[str]]:
        # Nothing needs undoing: every setting ends with the transaction (the reset's are committed before it)
        reset = reset_of(conn) if reset_of is not None else _pg_session_reset(conn)
        return _pg_read_only_statements(timeout, check, reset, _server_version(_dbapi_of(conn))), []

    return {'postgresql': postgres, 'sqlite': sqlite_read_only_statements}


def _sqlite_bind(value: Any) -> Any:
    """
    A bound value as SQLite takes it: the types sqlite3 has no adapter for, as text.

    ``Decimal`` as its exact text, a datetime, date or time in ISO 8601 (the
    text sqlite3's former default adapters wrote, which SQLite's date
    functions read). PostgreSQL's driver binds all of them itself.
    """
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat(' ')
    if isinstance(value, (date, clock_time)):
        return value.isoformat()
    return value


def _json_size(value: Any) -> int:
    """The bytes ``value`` takes as compact UTF-8 JSON: what the reply will carry."""
    return len(json.dumps(value, ensure_ascii=False, separators=(',', ':'), default=str).encode('utf-8'))


#: Characters :func:`_text_bytes` escapes and encodes at a time: what it copies, whatever the text's length.
_TEXT_SLICE = 1 << 18


def _plain_text(text: str) -> bool:
    """Whether ``text`` is its own JSON body: ASCII, printable, no quote and no backslash (nothing escaped)."""
    return text.isascii() and text.isprintable() and '"' not in text and '\\' not in text


def _text_bytes(text: str) -> int:
    """
    The bytes ``text`` takes as a JSON string in the reply: quoted, escaped as json escapes it, UTF-8.

    Plain text (:func:`_plain_text`) is counted with no copy. Any other is
    counted a slice of :data:`_TEXT_SLICE` characters at a time, each slice
    plain or escaped by json's own ``encode_basestring`` and encoded: json
    escapes and encodes one character at a time, so the slices add up to
    the whole, and no copy of more than a slice (a few MiB at most, six
    bytes a character escaped) is ever made of a text of any length.
    """
    if _plain_text(text):
        return len(text) + 2
    size = 2
    for start in range(0, len(text), _TEXT_SLICE):
        part = text[start : start + _TEXT_SLICE]
        size += len(part) if _plain_text(part) else len(encode_basestring(part).encode('utf-8')) - 2
    return size


def _float_bytes(value: float) -> int:
    """The bytes a float takes in the reply's JSON: its repr, or NaN, Infinity, -Infinity as json writes them."""
    if value - value == 0:
        return len(repr(value))
    if value != value:
        return 3
    return 8 if value > 0 else 9


def _scalar_bytes(value: Any) -> int:
    """The bytes one value takes in the reply's compact JSON, exactly as :func:`_json_size` counts it."""
    kind = value.__class__
    if kind is str:
        return _text_bytes(value)
    if value is None:
        return 4
    if kind is bool:
        return 4 if value else 5
    if kind is int:
        return len(repr(value))
    if kind is float:
        return _float_bytes(value)
    if kind is dict and len(value) == 1:
        # A tagged value (``{"$decimal": "1.10"}``, ``{"$ts": ...}``): its key and string, the braces and the colon
        ((key, text),) = value.items()
        if key.__class__ is str and text.__class__ is str:
            return _text_bytes(key) + _text_bytes(text) + 3
    return _json_size(value)


def _shape_value(value: Any) -> Any:
    """
    One value as the wire carries it to the node: the tagged-value codec alone (``encode_value``).

    The types ``self.database`` promises come back as they are: ``bytes``
    (a bytea's ``memoryview`` among them), ``Decimal``, ``datetime``,
    ``date`` and ``time`` tagged, json and jsonb as the objects and lists
    they are, an array as a list. R10's ``sanitize_value`` (every value
    made JSON text for a model) is the node tool layer's, never the door's:
    it turned a bytea into ``'<memory at 0x...>'``, a numeric into a float,
    a date into a string and a json value into its text.
    """
    return encode_value(value)


#: The tagged types :func:`_shaped` writes itself, by their exact class: the tag ``encode_value`` gives each, and
#: the bytes the tag adds to the value's text in the reply (``{"<tag>":"<text>"}``: the tag quoted, the text's
#: quotes, the braces and the colon). The text is ASCII with nothing escaped (``str`` of a Decimal, ``isoformat``).
_TAGGED: Dict[type, Tuple[str, int]] = {
    kind: (tag, len(tag) + 7)
    for kind, tag in ((Decimal, '$decimal'), (datetime, '$ts'), (date, '$date'), (clock_time, '$time'))
}


def _shaped(values: Any, room: Optional[int] = None) -> Optional[Tuple[List[Any], int]]:
    """
    A converted row's values as the node gets them, and the bytes they take in the reply, in one pass.

    The same values as ``encode_value(row)`` and the same
    size as :func:`_json_size` of them as a list, decided by each value's
    class with no call for the common ones: a str, int,
    float, bool or None is its own encoded form (the codec passes those
    through), so it is sized where it stands, its JSON counted without
    writing it; a Decimal, datetime, date or time becomes its tag
    (``{"$decimal": str(v)}``, ``{"$ts": v.isoformat()}``, ...), written
    here as ``encode_value`` writes it (:data:`_TAGGED`); any other value
    goes through :func:`_shape_value` and is sized as what that
    gives.
    ``room``: the row is refused (None) when its text and binary values'
    lengths alone pass it, before any text or binary value is shaped or
    any text escaped to be counted (base64 and JSON only make it larger);
    None, no such check.
    """
    shaped = list(values)
    size = len(shaped) + 1 if shaped else 2
    floor = 0
    later: List[int] = []
    for position, value in enumerate(shaped):
        kind = value.__class__
        if kind is str:
            floor += len(value)
            # _plain_text, inline: the commonest value
            if value.isascii() and value.isprintable() and '"' not in value and '\\' not in value:
                size += len(value) + 2
            else:
                # Escaped or past ASCII: counted after the floor is checked
                later.append(position)
        elif kind is int:
            size += len(repr(value))
        elif value is None:
            size += 4
        elif kind is bool:
            size += 4 if value else 5
        elif kind is float:
            size += _float_bytes(value)
        elif kind in _TAGGED:
            tag, extra = _TAGGED[kind]
            text = str(value) if kind is Decimal else value.isoformat()
            shaped[position] = {tag: text}
            size += len(text) + extra
        else:
            if isinstance(value, (str, bytes, bytearray, memoryview)):
                floor += len(value)
            later.append(position)
    if room is not None and floor > room:
        return None
    for position in later:
        value = shaped[position]
        if value.__class__ is not str:
            value = shaped[position] = _shape_value(value)
        size += _scalar_bytes(value)
    return shaped, size


class _Frags(list):
    """
    A PostgreSQL row's values as their reply JSON, one UTF-8 fragment each: what :func:`_as_row` joins into the
    row's bytes in the node's row mode.
    """


class _Charged(list):
    """
    A joined chunked row's column texts, with what its first part reserved in the byte pool (``charge``).

    The reader owns it: :meth:`_Rows.encode` lets each value go as it writes
    it, and the door moves ``charge`` to wherever the row's bytes live next
    (its cursor's pending rows, its page, the reply).
    """

    __slots__ = ('charge',)


#: What a kept row (a RawJSON) holds beside its bytes, counted with them in the byte pool.
_ROW_OBJECT_BYTES = 64

#: The opening of an object row written inside the escape (``{"$object":{``).
_ESCAPED_ROW_OPEN = b'{' + encode_basestring(ESCAPE).encode('utf-8') + b':{'
#: The bytes the escape adds to a row: its opening past the row's own brace, and one closing brace.
_ESCAPED_ROW_BYTES = len(_ESCAPED_ROW_OPEN)


def _entry_bytes(columns: List[Any]) -> int:
    """The bytes an object row's keys add to its list form in the reply: each name as JSON, and its colon."""
    return sum(_text_bytes(str(column)) + 1 for column in columns)


def _row_escaped(key: str, value: Any, fragment: bool) -> bool:
    """
    Whether a one-key object row ``{key: value}`` goes inside the escape: when the node would read it as no row.

    The node reads a tag's key over a string as that tag's value, and the
    escape's key over an object as the object inside it; under any other
    value either key is the row's own, so the row goes as it is, no deeper.
    ``value`` is a PostgreSQL row's reply JSON (``fragment``, compact, so
    its first byte names its type) or a shaped value.
    """
    if key == ESCAPE:
        return value[:1] == b'{' if fragment else isinstance(value, dict)
    if key in ESCAPED_KEYS:
        return value[:1] == b'"' if fragment else isinstance(value, str)
    return False


def _as_row(values: List[Any], size: int, columns: List[Any], entries: int, row_mode: str) -> Tuple[Any, int]:
    """
    A shaped row in the node's row mode, and its bytes in the reply (``size`` and ``entries`` from the above).

    A PostgreSQL row (:class:`_Frags`) becomes its reply JSON's bytes, which
    are what is kept, counted and answered: ``[v,...]``, or
    ``{"name":v,...}``. An object row with a duplicated column name holds
    fewer keys than values, as before (the last value wins, in the first
    one's place, as a dict does); it is sized as it is written. An object
    row of one key the node would read as a tagged value or as the escape
    (:func:`_row_escaped`) goes inside the escape,
    ``{"$object":{"name":v}}``, so the node reads it back as the row; any
    other row goes as it is, no deeper.

    A row's fragments are joined ONCE, and the fragments let go (the list
    emptied) before its RawJSON is made, so a value is held at most twice at
    any moment here (the brackets were two whole copies, and the
    caller's fragments a third).
    """
    if values.__class__ is _Frags:
        parts: List[bytes]
        if row_mode != 'object':
            parts = [b'[']
            for index in range(len(values)):
                if index:
                    parts.append(b',')
                parts.append(values[index])
            parts.append(b']')
        else:
            pairs: Dict[str, bytes] = {}
            for index in range(min(len(columns), len(values))):
                pairs[str(columns[index])] = values[index]
            # A row of one key the node would read as a tag (or as the escape) goes inside the escape
            escaped = len(pairs) == 1 and _row_escaped(*next(iter(pairs.items())), True)
            parts = [_ESCAPED_ROW_OPEN if escaped else b'{']
            for index, key in enumerate(list(pairs)):
                if index:
                    parts.append(b',')
                parts.append(encode_basestring(key).encode('utf-8'))
                parts.append(b':')
                parts.append(pairs[key])
            parts.append(b'}}' if escaped else b'}')
            pairs.clear()
        # No name in this frame holds a fragment past here (a loop's variable would keep the last one alive)
        values.clear()
        joined = b''.join(parts)
        parts.clear()
        written = RawJSON(joined)
        del joined
        return written, (size if row_mode != 'object' else len(written))
    if row_mode != 'object':
        return values, size
    row = dict(zip(columns, values))
    written = size + entries if len(row) == len(columns) == len(values) else _json_size(row)
    # A row of one key the node would read as a tag (or as the escape) goes inside the escape
    if len(row) == 1 and _row_escaped(*next(iter(row.items())), False):
        return {ESCAPE: row}, written + _ESCAPED_ROW_BYTES
    return row, written


def _reply_rows(rows: List[Any]) -> List[Any]:
    """
    The rows of a reply as the listener takes them: a row kept as its reply bytes stays those bytes.

    The listener frames a :class:`~ai.egress.doors.RawJSON` verbatim
    (``encode_message``) and pages it by its length (service ``_row_bytes``),
    so no result's Python objects are built at the reply either; a row kept
    as plain bytes is marked so here, never parsed. Rows of Python values
    (SQLite's, a utility's) pass as they are.
    """
    return [RawJSON(row) if row.__class__ is bytes else row for row in rows]


# ==== Reading PostgreSQL rows: each value from its text straight to its reply JSON ===================
#
# psycopg2 converts each value as it reads a row (a numeric to a Decimal, an array to a list of them, json to dicts
# and lists), and the Python form of some types is many times their text: a numeric[] of a million elements is about
# 2 MB on the wire and over 100 MB of Decimals. So every node statement's cursor is given, before it runs, one
# typecaster that returns the text as it came for EVERY type psycopg2 would convert (_RAW_TEXT_OPTION,
# DatabaseBackend._on_pg_cursor), and the door writes each value from that text straight to the JSON the reply
# carries (:class:`_Plan`), counting its bytes as it writes and stopping at the room left, with no Python object
# kept per element: the same bytes as psycopg2's value through the wire's codec (``encode_value``) and json
# (test_shaping_corpus pins it, type by type). A kept row is held as its reply bytes (:func:`_as_row`): what is
# counted is what is held. The types are decided once per result, from its description.

#: The execution option that marks a node statement: its cursor reads every type psycopg2 converts as raw text.
_RAW_TEXT_OPTION: Dict[str, Any] = {'rr_raw_text': True}

#: A row the door reads as past the cap: the server's guard flagged it (its values came NULL), or its values' reply
#: JSON passed the room left. Never kept; the reader answers the overflow.
_OVER_CAP = object()

#: The most text a value of a type the door has no text shaper for (:class:`_Plan`, ``caster``) is converted from by
#: psycopg2's own caster, one value at a time: past it the value is refused as past the cap. No type psycopg2
#: or SQLAlchemy registers takes this path (each has a shaper); a type a deployment registers on its connections would.
CASTER_TEXT_MAX = 1024 * 1024

#: Pieces of a large value's JSON joined at a time while it is written (:class:`_Writer`): what is held besides the
#: output, whatever the value's element count.
_PIECES = 4096

#: The text of a whole int, int8, int2 or oid array cut at a time by the fast paths (a cut is made at a comma).
_ARRAY_SLICE = 1 << 20

#: psycopg2's own typecasters by type OID, as they are before the door gives a cursor its raw one; read once.
_CASTERS: Optional[Dict[int, Any]] = None


def _pg_casters() -> Dict[int, Any]:
    """psycopg2's typecasters by type OID: every one registered globally (text, binary, arrays, json, ranges)."""
    global _CASTERS
    if _CASTERS is None:
        import psycopg2.extensions as extensions

        casters = dict(extensions.string_types)
        casters.update(extensions.binary_types)
        _CASTERS = casters
    return _CASTERS


def _raw_text(value: Any, cursor: Any) -> Any:
    """The door's typecaster: a value's text as PostgreSQL sent it (None for NULL), unconverted."""
    return value


#: The door's raw-text typecasters, by the connection's own types they cover besides the global ones; built once each.
_RAW_TYPES: Dict[FrozenSet[int], Any] = {}


def _connection_casters(dbapi_cursor: Any) -> Dict[int, Any]:
    """
    The typecasters registered on a cursor's connection, by type OID.

    SQLAlchemy's psycopg2 dialect registers uuid and uuid[] on every
    connection it opens, and hstore and its array where the extension is
    installed (``register_uuid``, ``register_hstore`` on the connection,
    not globally); psycopg2 converts with them before its global ones. Empty
    for a cursor with no psycopg2 connection (a stand-in).
    """
    connection = getattr(dbapi_cursor, 'connection', None)
    casters: Dict[int, Any] = {}
    for registry in ('string_types', 'binary_types'):
        found = getattr(connection, registry, None)
        if isinstance(found, dict):
            casters.update(found)
    return casters


def _raw_oids(connection: Optional[Dict[int, Any]] = None) -> List[int]:
    """
    The types a node statement's cursor reads as raw text: every type psycopg2 would convert.

    The global typecasters' types, and those of ``connection``'s own (:func:`_connection_casters`). A type with
    no caster at all reaches the door as its text anyway (psycopg2's default).
    """
    oids = set(_pg_casters())
    oids.update(connection or ())
    return sorted(oids)


def _raw_text_type(connection: Optional[Dict[int, Any]] = None) -> Any:
    """psycopg2's typecaster object returning raw text for every OID of :func:`_raw_oids`, registered per cursor."""
    own = frozenset(connection or ())
    raw = _RAW_TYPES.get(own)
    if raw is None:
        import psycopg2.extensions as extensions

        raw = _RAW_TYPES[own] = extensions.new_type(tuple(_raw_oids(connection)), 'RR_RAW_TEXT', _raw_text)
    return raw


def _server_version(dbapi_connection: Any) -> int:
    """
    The server's ``server_version_num`` as psycopg2 holds it from the connect (libpq's ``PQserverVersion``): no
    round trip; 0 when the connection gives none (a stand-in).
    """
    try:
        return int(getattr(dbapi_connection, 'server_version', 0) or 0)
    except (TypeError, ValueError):
        return 0


def _probe_client_check(dbapi_connection: Any) -> Optional[bool]:
    """
    Whether the server takes a non-zero ``client_connection_check_interval`` (:data:`_CLIENT_CHECK_PROBE`).

    Set for the probe's own transaction only (``set_config(..., true)``),
    then rolled back: nothing of it stays on the connection or the pooler's
    server connection. True when it is taken; False when the server refuses
    the value (SQLSTATE 22023, its check hook: the platform cannot check a
    client); None for any other failure (unknown: probed again on the next
    connection). Never raises; the connection is left idle.
    """
    taken: Optional[bool] = True
    try:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute(_CLIENT_CHECK_PROBE)
        finally:
            cursor.close()
    except Exception as exc:
        forget_frames(exc)
        taken = False if getattr(exc, 'pgcode', None) == _PG_INVALID_PARAMETER else None
        _log.debug('database door: the client check probe failed (%s)', type(exc).__name__)
    try:
        dbapi_connection.rollback()
    except Exception as exc:
        forget_frames(exc)
        _log.debug('database door: rolling back the client check probe failed (%s)', type(exc).__name__)
    return taken


def _require_conforming_strings(dbapi_connection: Any) -> None:
    """
    Refuse a PostgreSQL session that reads a backslash in '...' as an escape.

    psycopg2 quotes a value as E'...' when the session's
    standard_conforming_strings was off at the connect, and never looks
    again; with it on again later, the server reads that E string's ``\\'``
    as a quote and the value runs as code. The door sends no startup
    option to set it (PgBouncer refuses a client's ``options``); a session
    that reports it off at the connect, or later (a RESET), is never used,
    as R10 refuses one. With the server's default, on, nothing changes.

    Raises:
        DoorRefusal: The session reads backslashes as escapes.
    """
    status = getattr(dbapi_connection, 'get_parameter_status', None)
    if status is not None and status('standard_conforming_strings') != 'on':
        raise DoorRefusal(_PG_ESCAPING_SESSION)


def _utf8_len(text: str) -> int:
    """The bytes ``text`` takes as UTF-8: its length when it is ASCII, with no copy."""
    return len(text) if text.isascii() else len(text.encode('utf-8'))


def _value_json(value: Any) -> str:
    """Any value a driver returned, as the reply writes it: the wire's codec (``encode_value``), then compact JSON."""
    return json.dumps(encode_value(value), ensure_ascii=False, separators=(',', ':'))


class _Exact(Exception):
    """A text a shaper does not take as it stands: its value is psycopg2's caster's, through the codec (exact)."""


class _Slot:
    """
    A place in a :class:`_Writer`'s output that is filled once what follows it is known (json's ``$object`` escape).

    Attributes:
        text: What stands there (empty until filled).
        open: Whether it may still be filled; a closed slot is joined with the text around it.
    """

    __slots__ = ('text', 'open')

    def __init__(self) -> None:
        """Empty and open."""
        self.text = ''
        self.open = True


class _Writer:
    """
    One large value's reply JSON as it is written: its pieces joined a slice at a time, its UTF-8 bytes counted.

    Holds the output and at most :data:`_PIECES` pieces besides it, so no
    Python object per element outlives its slice. :meth:`put` answers
    False once the bytes pass ``room``: the writer stops there.

    Pieces are str, or, for a writer made with ``empty=b''``, UTF-8 bytes
    (:func:`_json_json_bytes`). With ``grow``, what the value is written
    past ``allowance`` bytes is counted as it is written: ``grow``
    is called with ``rate`` times each step of it (at least
    :data:`~.charge.GROWTH_STEP`) before the writer goes on, and may raise to
    refuse the value.

    Attributes:
        room: The most bytes the value may take.
        size: The bytes written so far.
    """

    __slots__ = ('room', 'size', '_pieces', '_chunks', '_slots', '_empty', '_grow', '_allowance', '_rate')

    def __init__(
        self,
        room: int,
        empty: Any = '',
        grow: Optional[Callable[[int], None]] = None,
        allowance: int = 0,
        rate: int = GROWTH_RATE,
    ) -> None:
        """Nothing written."""
        self.room = room
        self.size = 0
        self._pieces: List[Any] = []
        self._chunks: List[Any] = []
        self._slots = 0
        self._empty = empty
        self._grow = grow
        self._allowance = allowance
        self._rate = rate

    def put(self, piece: Any) -> bool:
        """Add a piece; False once the value is past its room."""
        self._pieces.append(piece)
        self.size += len(piece) if piece.__class__ is not str or piece.isascii() else len(piece.encode('utf-8'))
        if self._grow is not None and self.size > self._allowance:
            self._more()
        if len(self._pieces) >= _PIECES:
            self._flush()
        return self.size <= self.room

    def _more(self) -> None:
        """The value is written past what was counted for it: the next step counted first."""
        step = max(self.size - self._allowance, GROWTH_STEP)
        assert self._grow is not None
        self._grow(self._rate * step)
        self._allowance += step

    def slot(self) -> _Slot:
        """A place to fill later (:meth:`fill`), at the end of what is written."""
        slot = _Slot()
        slot.text = self._empty
        self._pieces.append(slot)
        self._slots += 1
        return slot

    def fill(self, slot: _Slot, text: Any) -> bool:
        """Put ``text`` in ``slot`` and close it; False once the value is past its room."""
        slot.text = text
        self.size += _utf8_len(text) if text.__class__ is str else len(text)
        if self._grow is not None and self.size > self._allowance:
            self._more()
        self.close(slot)
        return self.size <= self.room

    def close(self, slot: _Slot) -> None:
        """Close ``slot`` as it stands: it is joined with the text around it from now on."""
        if slot.open:
            slot.open = False
            self._slots -= 1

    def _flush(self) -> None:
        """Join the pieces: every run of text and closed slots one string, an open slot kept apart."""
        join = self._empty.join
        run: List[Any] = []
        for piece in self._pieces:
            if piece.__class__ is _Slot and piece.open:
                if run:
                    self._chunks.append(join(run))
                    run = []
                self._chunks.append(piece)
            else:
                run.append(piece.text if piece.__class__ is _Slot else piece)
        if run:
            self._chunks.append(join(run))
        self._pieces = []
        # Chunks of text and closed slots joined again once they are many (a long array of one-key objects)
        if len(self._chunks) >= _PIECES and not self._slots:
            self._chunks = [join([chunk.text if chunk.__class__ is _Slot else chunk for chunk in self._chunks])]

    def text(self) -> Any:
        """The value's JSON, whole (a str, or bytes for a writer of bytes)."""
        self._flush()
        return self._empty.join([chunk.text if chunk.__class__ is _Slot else chunk for chunk in self._chunks])


# ---- Scalars ---------------------------------------------------------------------------------------------------

#: An integer as PostgreSQL's int2, int4, int8 and oid outputs write it, which is ``repr(int(text))`` as it stands.
_INT_TEXT = re.compile('0|-?[1-9][0-9]*+')


def _int_json(text: str) -> str:
    """An int2, int4, int8 or oid (psycopg2's int): its text, which is the int's JSON (else the caster's)."""
    if _INT_TEXT.fullmatch(text) is None:
        raise _Exact()
    return text


def _float_json(text: str) -> str:
    """A float4 or float8 (psycopg2's float): ``repr`` of the float, NaN and the infinities as json writes them."""
    try:
        value = float(text)
    except ValueError:
        raise _Exact() from None
    if value != value:
        return 'NaN'
    if value == math.inf:
        return 'Infinity'
    if value == -math.inf:
        return '-Infinity'
    return repr(value)


def _bool_json(text: str) -> str:
    """A bool (psycopg2's ``t`` and ``f``): true or false (any other text is the caster's, which refuses it)."""
    if text == 't':
        return 'true'
    if text == 'f':
        return 'false'
    raise _Exact()


#: A numeric as PostgreSQL writes a finite one: a sign, whole digits, and a fraction (never an exponent).
_NUMERIC_TEXT = re.compile(r'-?([0-9]++)(?:\.([0-9]++))?')


def _decimal_text(text: str) -> str:
    """
    ``str(Decimal(text))``, built from the text: what ``{"$decimal": ...}`` carries.

    ``str`` of a Decimal writes its digits as they are, in plain notation,
    unless the exponent is positive or the digits start more than six
    places after the point: then in scientific notation (``0.0000001`` is
    ``1E-7``, ``0.0000000`` is ``0E-7``). PostgreSQL never writes an
    exponent, so a numeric whose whole part is not 0, or whose fraction
    starts with fewer than six zeros, is its own text. Any other (a whole
    part with leading zeros, the six-zero forms, NaN, the infinities) is
    ``str`` of the Decimal itself: one value, never one per element kept.
    """
    found = _NUMERIC_TEXT.fullmatch(text)
    if found is not None:
        whole, fraction = found.group(1), found.group(2)
        if whole[0] != '0':
            return text
        if whole == '0':
            if fraction is None:
                return text
            digits = fraction.lstrip('0')
            zeros = len(fraction) - len(digits) if digits else len(fraction) - 1
            if zeros < 6:
                return text
    return str(Decimal(text))


def _decimal_json(text: str) -> str:
    """A numeric (psycopg2's Decimal), as the codec tags it: ``{"$decimal":"<str of the Decimal>"}``."""
    return '{"$decimal":"' + _decimal_text(text) + '"}'


def _text_json(text: str, room: int) -> Optional[str]:
    """A text-like value (psycopg2's str): the JSON string json writes; None past ``room`` (counted first)."""
    if len(text) + 2 > room:
        return None
    return encode_basestring(text)


# ---- Large values from their UTF-8 bytes ------------------------------------------------------------
#
# A chunked row's text, json and jsonb columns arrive as their UTF-8 bytes (each column its own buffer) and are
# written to their JSON from those bytes, with no str of the value: a str is 1, 2 or 4 bytes a character by its
# widest one, so one emoji made a text's str and its JSON str four times its bytes each, and json's escaping made a
# control character six. Bytes are what they are; what escaping adds is counted on them first, exactly.

#: The bytes a large value is scanned, escaped and checked as UTF-8 at a time: the most any of those steps copies
#: (six times it, escaped), whatever the value's length, within the row's own overhead (``charge.ROW_OVERHEAD``).
_SCAN_SLICE = 4096

#: Each byte json escapes in a string (``encode_basestring``: the quote, the backslash and every control character),
#: and what it writes for it: json's own table, so the bytes are its bytes. No other byte is escaped, and none of
#: these is ever part of a longer UTF-8 character, so escaping the bytes is escaping the characters.
_ESCAPES: Dict[int, bytes] = {
    ord(char): escaped.encode('ascii') for char, escaped in ESCAPE_DCT.items() if len(char) == 1 and ord(char) < 0x80
}

#: Any byte of :data:`_ESCAPES`.
_ESCAPED_BYTE = re.compile(rb'[\x00-\x1f"\\]')

#: Each byte as what escaping adds to it (0, 1 or 5): a slice translated by it and counted is its escaping's growth.
_ESCAPE_GROWTH = bytes(len(_ESCAPES[byte]) - 1 if byte in _ESCAPES else 0 for byte in range(256))

#: Every byte json writes as it is: deleted from a slice, what is left is the bytes it escapes.
_UNESCAPED = bytes(byte for byte in range(256) if byte not in _ESCAPES)

#: Each byte as 1 when it continues a UTF-8 character (0x80 to 0xBF), else 0: a value's characters, counted.
_CONTINUATION = bytes(1 if 0x80 <= byte < 0xC0 else 0 for byte in range(256))

#: A lead byte of a character past U+FFFF (a str of it is 4 bytes a character), and of one past U+00FF (2 bytes).
_WIDE4 = re.compile(rb'[\xf0-\xf4]')
_WIDE2 = re.compile(rb'[\xc4-\xef]')

#: A json ``\u`` escape of a surrogate (it makes a character past U+FFFF), and of any character past U+00FF.
_ESCAPE_WIDE4 = re.compile(rb'\\u[dD][89abAB]')
_ESCAPE_WIDE2 = re.compile(rb'\\u(?!00)')


def _check_utf8(raw: Any) -> None:
    """
    Refuse bytes that are not UTF-8, as ``str(raw, 'utf-8')`` does, a slice at a time, keeping no str of them.

    Raises:
        UnicodeDecodeError: Not UTF-8 (a database of another encoding, SQL_ASCII, may hold any bytes).
    """
    decoder = codecs.getincrementaldecoder('utf-8')()
    with memoryview(raw) as view:
        for start in range(0, len(view), _SCAN_SLICE):
            decoder.decode(view[start : start + _SCAN_SLICE])
    decoder.decode(b'', True)


def _escape_growth(raw: Any) -> int:
    """
    The bytes json's escaping adds to ``raw`` (UTF-8 bytes): one for a quote, a backslash, ``\\b \\f \\n \\r \\t``,
    five for any other control character. One scan when there is none; else a slice at a time, at C speed.
    """
    with memoryview(raw) as view:
        if _ESCAPED_BYTE.search(view) is None:
            return 0
        growth = 0
        for start in range(0, len(view), _SCAN_SLICE):
            counted = bytes(view[start : start + _SCAN_SLICE]).translate(_ESCAPE_GROWTH)
            growth += counted.count(1) + 5 * counted.count(5)
        return growth


def _escape_into(out: bytearray, at: int, raw: Any) -> int:
    """
    Write ``raw`` (UTF-8 bytes) into ``out`` from ``at`` as json escapes it, a slice at a time; returns where it ended.

    The backslash first (every other escape writes one), then each other byte escaped that the slice holds.
    Written through a memoryview: a bytearray's slice assignment from anything but a bytearray copies the
    source whole first.
    """
    with memoryview(raw) as view, memoryview(out) as target:
        if _ESCAPED_BYTE.search(view) is None:
            target[at : at + len(view)] = view
            return at + len(view)
        for start in range(0, len(view), _SCAN_SLICE):
            piece = bytes(view[start : start + _SCAN_SLICE])
            if _ESCAPED_BYTE.search(piece) is not None:
                present = set(piece.translate(None, _UNESCAPED))
                if 0x5C in present:
                    piece = piece.replace(b'\\', b'\\\\')
                for byte in present:
                    if byte != 0x5C:
                        piece = piece.replace(bytes((byte,)), _ESCAPES[byte])
            target[at : at + len(piece)] = piece
            at += len(piece)
    return at


def _text_json_owned(cell: List[Any], room: int, grow: Optional[Callable[[int], None]] = None) -> Optional[bytearray]:
    """
    :func:`_text_json` of the UTF-8 bytes in ``cell`` (a chunked row's column, which it takes), as UTF-8 bytes.

    The same bytes as ``encode_basestring(text).encode('utf-8')``, with no
    str of the value. Its size is known before a byte is written (its
    length, the quotes and what escaping adds, :func:`_escape_growth`): None
    past ``room`` (the cap was checked only once the escaped str
    existed). What escaping adds is counted first (``grow``, at
    :data:`~.charge.ESCAPE_RATE`); the column's bytes are let go once written.
    """
    raw = cell.pop()
    growth = _escape_growth(raw)
    size = len(raw) + 2 + growth
    if size > room:
        return None
    if growth and grow is not None:
        grow(ESCAPE_RATE * growth)
    out = bytearray(size)
    out[0] = 0x22
    end = _escape_into(out, 1, raw)
    del raw
    out[end] = 0x22
    return out


#: A value at least this long as a str (a whole row's: one no guard sends in parts, a node's FETCH of its own cursor)
#: is written from it a slice at a time, its cost on top of the gate's reservation counted first.
_LARGE_TEXT = 64 * 1024

#: The bytes the gate reserved for a whole row per byte of its values' text (``pg_gate.RESERVE_FACTOR``): what a
#: str value's cost is counted beyond (:func:`_str_cost`).
_ROW_RESERVED = 3


def _str_width(text: str) -> int:
    """The bytes a character of ``text`` takes as CPython holds it: 1, 2 or 4, by its widest character."""
    if text.isascii():
        return 1
    widest = ord(max(text))
    return 1 if widest < 0x100 else 2 if widest < 0x10000 else 4


def _str_utf8(text: str) -> Tuple[int, int]:
    """
    A str's UTF-8 bytes and what json's escaping adds to them, a slice at a time (no copy past a slice).

    Returns:
        ``(length, growth)``.
    """
    if text.isascii() and _ESCAPED_TEXT.search(text) is None:
        return len(text), 0
    length = growth = 0
    for start in range(0, len(text), _SCAN_SLICE):
        piece = text[start : start + _SCAN_SLICE].encode('utf-8')
        length += len(piece)
        growth += _escape_growth(piece)
    return length, growth


#: Any character json escapes in a string (the str form of :data:`_ESCAPED_BYTE`).
_ESCAPED_TEXT = re.compile('[\x00-\x1f"\\\\]')


def _str_cost(held: int, length: int) -> int:
    """
    What a large str value costs beyond what the gate reserved for its row, ``held`` being the most it holds at once.

    The gate reserved :data:`_ROW_RESERVED` times its text's bytes when the
    row arrived (``pg_gate.row_charge``). ``held`` counts libpq's two copies
    of the row (its input buffer, grown to the message, and the result
    psycopg2 reads, both kept until the next FETCH: :data:`_LIBPQ_COPIES`)
    beside what Python holds: measured, the read path held four times a
    plain text's bytes against the gate's three.
    """
    return max(0, held - _ROW_RESERVED * length)


#: libpq's copies of a whole row while the door shapes it: its input buffer and the result (:func:`_str_cost`).
_LIBPQ_COPIES = 2


def _text_json_str(text: str, room: int, grow: Optional[Callable[[int], None]] = None) -> Optional[bytearray]:
    """
    :func:`_text_json` of a large str (a whole row's value: the read path's), written as UTF-8 bytes.

    The same bytes as ``encode_basestring(text).encode('utf-8')``, with no
    escaped str and no whole UTF-8 copy: its size is counted first, a slice
    at a time (:func:`_str_utf8`), the cap checked before any copy, and what
    it holds beyond the gate's reservation reserved (``grow``) before a byte
    is written: libpq's row, the str psycopg2 made (1, 2 or 4 bytes a
    character), the JSON being written, then the JSON and the row's join.
    """
    length, growth = _str_utf8(text)
    size = length + 2 + growth
    if size > room:
        return None
    if grow is not None:
        grow(_str_cost(_LIBPQ_COPIES * length + max(sys.getsizeof(text) + size, 2 * size), length))
    out = bytearray(size)
    at = 1
    out[0] = 0x22
    for start in range(0, len(text), _SCAN_SLICE):
        at = _escape_into(out, at, text[start : start + _SCAN_SLICE].encode('utf-8'))
    out[at] = 0x22
    return out


def _utf8_shape(raw: Any) -> Tuple[int, int, int]:
    """
    A json value's characters, and the bytes a character of its str and of what it is written as, from its bytes.

    Read before any str of it is made (:func:`~.charge.json_text_cost`):
    the characters are its bytes less those that continue a character; its
    str is 4 bytes a character with a lead byte past U+FFFF, 2 past U+00FF,
    else 1; what its ``\\u`` escapes make may be wider.

    Returns:
        ``(chars, width_in, width_out)``.
    """
    with memoryview(raw) as view:
        continuing = 0
        for start in range(0, len(view), _SCAN_SLICE):
            continuing += bytes(view[start : start + _SCAN_SLICE]).translate(_CONTINUATION).count(1)
        width_in = 4 if _WIDE4.search(view) else 2 if _WIDE2.search(view) else 1
        width_out = 4 if _ESCAPE_WIDE4.search(view) else 2 if _ESCAPE_WIDE2.search(view) else 1
        return len(view) - continuing, width_in, max(width_in, width_out)


def _bytea_json(text: str, room: int) -> Optional[str]:
    """
    A bytea in the hex output format, as the codec tags psycopg2's bytes: ``{"$bytes":"<base64>"}``.

    Its size is known from the text's length before anything is decoded;
    None past ``room``. The escape output format is the caster's.
    """
    if not text.startswith('\\x'):
        raise _Exact()
    count = (len(text) - 2) // 2
    if 4 * ((count + 2) // 3) + 13 > room:
        return None
    try:
        data = binascii.unhexlify(text[2:])
    except (binascii.Error, ValueError):
        raise _Exact() from None
    return '{"$bytes":"' + base64.b64encode(data).decode('ascii') + '"}'


def _bytea_json_bytes(raw: Any, room: int) -> Optional[bytes]:
    """
    :func:`_bytea_json` from the hex text's bytes as the chunk guard's parts joined them, written as UTF-8 bytes.

    The same JSON, with no str of the hex text, no slice of it and no str of
    the base64: the hex is read in place (a memoryview of the parts'
    buffer), its bytes go straight to base64, and the base64 into the JSON.
    """
    if bytes(raw[:2]) != b'\\x':
        raise _Exact()
    count = (len(raw) - 2) // 2
    if 4 * ((count + 2) // 3) + 13 > room:
        return None
    try:
        data = binascii.unhexlify(memoryview(raw)[2:])
    except (binascii.Error, ValueError):
        raise _Exact() from None
    encoded = base64.b64encode(data)
    del data
    return b''.join((b'{"$bytes":"', encoded, b'"}'))


def _bytea_json_owned(cell: List[Any], room: int) -> Optional[bytes]:
    """
    :func:`_bytea_json_bytes` of the one value in ``cell``, which it takes: the hex is let go once it is decoded.

    The caller holds the value only in ``cell``, so the parts'
    buffer is freed before the value's base64 is made: the hex, its bytes
    and its base64 are never all held at once. A text the hex shaper does
    not take (the escape output format) is put back in ``cell`` and
    :class:`_Exact` raised, for the caster.
    """
    raw = cell.pop()
    if bytes(raw[:2]) != b'\\x':
        cell.append(raw)
        raise _Exact()
    count = (len(raw) - 2) // 2
    if 4 * ((count + 2) // 3) + 13 > room:
        return None
    try:
        # Read in place: a slice of a column's buffer (a bytearray) would copy it
        with memoryview(raw) as view:
            data = binascii.unhexlify(view[2:])
    except (binascii.Error, ValueError):
        cell.append(raw)
        raise _Exact() from None
    del raw
    encoded = base64.b64encode(data)
    del data
    return b''.join((b'{"$bytes":"', encoded, b'"}'))


#: A uuid's text as PostgreSQL writes it, which psycopg2's UUID caster gives back as the same text (str(UUID)).
_UUID_TEXT = re.compile('[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')


def _uuid_json(text: str) -> str:
    """A uuid (psycopg2's UUID; the codec writes its ``str``): its own text, quoted (another form: the caster's)."""
    if _UUID_TEXT.fullmatch(text) is None:
        raise _Exact()
    return '"' + text + '"'


# ---- hstore ------------------------------------------------------------------------------------------------------

#: An hstore's text as hstore_out writes it: ``"key"=>"value"`` or ``"key"=>NULL`` pairs joined by ``, ``, each
#: string's ``"`` and ``\`` escaped with a backslash (no other escape; psycopg2's parser does not read one across a
#: newline, so neither does this). A string's body is written unrolled (runs of plain characters between escapes),
#: with possessive repeats (Python 3.11 and later; the engine embeds 3.12): the whole text is checked with no
#: backtracking state kept (plain repeats keep state that grows with the text).
_HSTORE_BODY = r'[^"\\]*+(?:\\.[^"\\]*+)*+'
_HSTORE_PAIR = f'"{_HSTORE_BODY}"=>(?:NULL|"{_HSTORE_BODY}")'
#: One pair, its key and value (None for NULL) as groups, and its separator: the scan of an hstore with escapes.
_HSTORE_ONE_PLAIN = r'"([^"\\]*(?:\\.[^"\\]*)*)"=>(?:NULL|"([^"\\]*(?:\\.[^"\\]*)*)")(, )?'
try:
    _HSTORE_ONE = re.compile(f'"({_HSTORE_BODY})"=>(?:NULL|"({_HSTORE_BODY})")(, )?')
    _HSTORE_TEXT: Optional[re.Pattern[str]] = re.compile(f'(?:{_HSTORE_PAIR}(?:, {_HSTORE_PAIR})*+)?')
except re.error:
    # A Python before 3.11 has no possessive repeats: the check scans pair by pair instead (_hstore_form)
    _HSTORE_ONE = re.compile(_HSTORE_ONE_PLAIN)
    _HSTORE_TEXT = None

#: An hstore string's escape as psycopg2's parser reads it (``\\"`` a quote, ``\\\\`` a backslash), and its unescape.
_HSTORE_ESCAPE = re.compile(r'\\(.)')


def _hstore_form(text: str) -> bool:
    """Whether ``text`` is an hstore as hstore_out writes it: checked whole (possessive), or pair by pair."""
    if _HSTORE_TEXT is not None:
        return _HSTORE_TEXT.fullmatch(text) is not None
    pos = 0
    while pos < len(text):
        pair = _HSTORE_ONE.match(text, pos)
        if pair is None or (pair.group(3) is None and pair.end() != len(text)):
            return False
        pos = pair.end()
    return not text.endswith(', ')


def _hstore_string(body: str) -> str:
    """An hstore string's body as psycopg2's parser reads it: each ``\\`` and the character after it, that character."""
    return _HSTORE_ESCAPE.sub(r'\1', body) if '\\' in body else body


def _hstore_json(text: str, room: int) -> Optional[str]:
    """
    An hstore as the codec writes the dict psycopg2 builds of it: a JSON object, pair by pair from the text.

    Checked whole against hstore_out's form first (another text is the
    caster's), then each pair written as it is read (each string unescaped
    as psycopg2's parser unescapes it, ``NULL`` null), its bytes counted,
    stopping at ``room``: no dict, no string kept per pair, so no
    pre-check of what a dict would hold is needed (the 4x bound and its
    1.3M-pair residual are gone). One pair whose key is a tag is written as
    the codec writes any such object, inside ``{"$object": ...}``.
    hstore_out never writes a key twice (hstore keeps one of each), so the
    pairs are written as they come, which is the dict's order.

    Returns:
        The JSON, or None past ``room``.
    """
    if not _hstore_form(text):
        raise _Exact()
    writer = _Writer(room)
    writer.put('{')
    pairs = 0
    first = ''
    for pair in _HSTORE_ONE.finditer(text):
        key = _hstore_string(pair.group(1))
        body = pair.group(2)
        value = 'null' if body is None else encode_basestring(_hstore_string(body))
        if not pairs:
            first = key
        if not writer.put(('' if not pairs else ',') + encode_basestring(key) + ':' + value):
            return None
        pairs += 1
    if not writer.put('}'):
        return None
    written = writer.text()
    if pairs == 1 and first in ESCAPED_KEYS:
        written = '{"$object":' + written + '}'
        if writer.size + 12 > room:
            return None
    return written


# ---- json and jsonb ---------------------------------------------------------------------------------------------

#: One JSON token after any whitespace: a string, a number (its whole part, then its fraction and exponent), a
#: punctuation mark, or a literal. PostgreSQL's json and jsonb hold only valid JSON (no NaN, no bare control
#: character in a string), so a text this does not read whole is the caster's.
_JSON_TOKEN = re.compile(
    r'[ \t\n\r]*+(?:("(?:[^"\\]++|\\.)*+")|(-?(?:0|[1-9][0-9]*+))((?:\.[0-9]++)?(?:[eE][-+]?[0-9]++)?)'
    r'|([{}\[\]:,])|(true|false|null))'
)

#: Trailing whitespace after a json value.
_JSON_SPACE = re.compile(r'[ \t\n\r]*+')


class _JsonObject:
    """
    One json object being written (:func:`_json_json`): its first key, whether every key is it, its place for an escape.

    A json (not jsonb) object may hold a key twice. It is written with every
    member as it stands: the node reads the reply with ``json.loads``, which
    keeps the last value in the first one's place, exactly as psycopg2's
    caster did on develop, so the node's value is the same with nothing kept
    per key here. The one case the codec must see is an
    object whose every key is one tag (``{"$bytes": 1, "$bytes": 2}`` is one
    member to json.loads): it is escaped as a one-member object is.

    Attributes:
        slot: Where ``{"$object":`` goes should every key be one tag.
        members: Its members so far.
        first: The first member's key, decoded.
        same: Whether every key so far is the first.
        key_next: Whether the next string is a key.
    """

    __slots__ = ('slot', 'members', 'first', 'same', 'key_next')

    def __init__(self, slot: _Slot) -> None:
        """Open, no member yet."""
        self.slot = slot
        self.members = 0
        self.first = ''
        self.same = True
        self.key_next = True


def _json_string(token: str) -> str:
    """
    A JSON string token as json writes the string it reads: as it stands when it holds no escape, or only json's own.

    A token whose every escape is the one json writes for its character
    (:data:`_JSON_CANONICAL_TEXT`) is its own JSON: it is never read and
    written again (the read and its escaped copy held twice the
    token, four bytes a character past U+FFFF).
    """
    if '\\' not in token or _JSON_CANONICAL_TEXT.fullmatch(token) is not None:
        return token
    return encode_basestring(json.loads(token))


#: :data:`_JSON_CANONICAL` over a str (a whole row's json, the read path's).
_JSON_CANONICAL_TEXT = re.compile(r'(?:[^\\]++|\\[\\"bfnrt]|\\u00(?:0[0-7bef]|1[0-9a-f]))*+')

#: :data:`_ESCAPE_WIDE4` and :data:`_ESCAPE_WIDE2` over a str.
_ESCAPE_WIDE4_TEXT = re.compile(r'\\u[dD][89abAB]')
_ESCAPE_WIDE2_TEXT = re.compile(r'\\u(?!00)')


def _json_json_large(text: str, room: int, unique: bool, grow: Callable[[int], None]) -> Optional[str]:
    """
    :func:`_json_json` of a large json str (a whole row's value: the read path's), its cost counted first.

    What it holds at most beyond the gate's reservation (:func:`_str_cost`):
    libpq's row, the str psycopg2 made, the tokenizer's copy of its largest
    string, the JSON written and its join (or, past ASCII, the pieces' UTF-8
    as they are counted), at the str's own width; a text with escapes json
    writes otherwise at :func:`~.charge.json_text_cost`. What the JSON grows
    past the text's length is counted as it is written.
    """
    width = _str_width(text)
    length = len(text) if width == 1 else _str_utf8(text)[0]
    chars, size = len(text), sys.getsizeof(text)
    if _JSON_CANONICAL_TEXT.fullmatch(text) is not None:
        written = chars * width
        held = _LIBPQ_COPIES * length + size + max(size + written + (0 if text.isascii() else length), 2 * written)
        rate = 2 * width + 1
    else:
        wide = 4 if _ESCAPE_WIDE4_TEXT.search(text) else 2 if _ESCAPE_WIDE2_TEXT.search(text) else 1
        held = (_LIBPQ_COPIES - 1) * length + json_text_cost(length, chars, width, max(width, wide))
        rate = 2 * max(width, wide) + 1
    grow(_str_cost(held, length))
    return _json_json(text, room, unique, grow, allowance=length, rate=rate)


def _json_json(
    text: str,
    room: int,
    unique: bool,
    grow: Optional[Callable[[int], None]] = None,
    allowance: int = 0,
    rate: int = GROWTH_RATE,
) -> Optional[str]:
    """
    A json or jsonb value as the codec writes what psycopg2's caster (``json.loads``) reads of it: compact JSON.

    Token by token from the text, with nothing kept per element: whitespace
    dropped; a string as it stands, or, holding an escape, read and written
    again as json writes it; a whole number as its digits (``-0`` as 0); any
    other number as json writes its float (``1E2`` is 100.0, past a double
    Infinity); an object holding one member whose key is a tag inside
    ``{"$object": ...}`` (the codec's escape). jsonb's text is canonical but
    not compact (``{"a": 1}``), so it is written again too. A json (not
    jsonb) object that holds a key twice keeps every member, which the
    node's json.loads reads as the caster's did (:class:`_JsonObject`); a
    whole number keeps its digits, up to Python's integer-digit limit, which
    the node's json.loads reads; past it the value is refused as a query
    failure (:func:`_json_integer_digits`), since the node could not read the
    reply that held it.

    Args:
        text: The value's text.
        room: The most bytes it may take.
        unique: jsonb (kept for the callers; json and jsonb are written alike now).
        grow: Called as the JSON is written past ``allowance`` bytes, with ``rate`` times each step
            (:class:`_Writer`); None: nothing counted.
        allowance: The bytes of JSON already counted.
        rate: What each byte past them costs.

    Returns:
        The JSON, or None past ``room``.

    Raises:
        DoorQueryFailure: A whole number past the node's integer-digit limit (:func:`_json_integer_digits`).
    """
    del unique
    writer = _Writer(room, '', grow, allowance, rate)
    stack: List[Any] = []
    pos = 0
    while True:
        found = _JSON_TOKEN.match(text, pos)
        if found is None:
            break
        pos = found.end()
        string, whole, tail, mark, word = found.groups()
        top = stack[-1] if stack else None
        if string is not None:
            if top is not None and top.__class__ is _JsonObject and top.key_next:
                key = string[1:-1] if '\\' not in string else json.loads(string)
                if not top.members:
                    top.first = key
                elif key != top.first:
                    top.same = False
                top.members += 1
                top.key_next = False
                piece = string if '\\' not in string else encode_basestring(key)
            else:
                piece = _json_string(string)
        elif whole is not None:
            if tail:
                piece = _float_json(whole + tail)
            else:
                _json_integer_digits(whole)
                piece = '0' if whole == '-0' else whole
        elif mark is not None:
            if mark == '{':
                stack.append(_JsonObject(writer.slot()))
            elif mark == '[':
                stack.append(None)
            elif mark in '}]':
                if not stack:
                    raise _Exact()
                closing = stack.pop()
                if closing.__class__ is _JsonObject:
                    if closing.members and closing.same and closing.first in ESCAPED_KEYS:
                        if not writer.fill(closing.slot, '{"$object":') or not writer.put('}}'):
                            return None
                        continue
                    writer.close(closing.slot)
            elif mark == ',' and top is not None and top.__class__ is _JsonObject:
                top.key_next = True
            piece = mark
        else:
            piece = word
        if not writer.put(piece):
            return None
    if stack or _JSON_SPACE.match(text, pos).end() != len(text) or not writer.size:
        raise _Exact()
    return writer.text()


#: :data:`_JSON_TOKEN` and :data:`_JSON_SPACE` over a value's UTF-8 bytes.
_JSON_TOKEN_BYTES = re.compile(_JSON_TOKEN.pattern.encode('ascii'))
_JSON_SPACE_BYTES = re.compile(_JSON_SPACE.pattern.encode('ascii'))

#: A json text whose every escape is the one json writes for its character (``encode_basestring``: ``\\"``,
#: ``\\\\``, ``\\b \\f \\n \\r \\t``, and ``\\u00xx`` in lower case for any other control character): each of its
#: strings is then its own JSON, byte for byte, and its keys compare as their characters do. Every jsonb text is
#: (PostgreSQL's escape_json writes exactly these), and a json text as PostgreSQL's functions write it. A backslash
#: is only ever inside a string in JSON, so the whole text is checked at once.
_JSON_CANONICAL = re.compile(rb'(?:[^\\]++|\\[\\"bfnrt]|\\u00(?:0[0-7bef]|1[0-9a-f]))*+')

#: The codec's tag keys as UTF-8 (:data:`~.values.ESCAPED_KEYS`), for :func:`_json_json_bytes`.
_ESCAPED_KEYS_BYTES = frozenset(key.encode('utf-8') for key in ESCAPED_KEYS)


def _json_json_bytes(raw: Any, room: int, grow: Optional[Callable[[int], None]] = None) -> bytes:
    """
    :func:`_json_json` of a json text's UTF-8 bytes whose escapes are all json's own (:data:`_JSON_CANONICAL`).

    The same JSON, as UTF-8 bytes, with no str of the value: a
    string is its own JSON as it stands (every escape in it is the one json
    writes), so it is copied, never read and written again; numbers, marks
    and literals are written as :func:`_json_json` writes them. What the
    JSON grows past the text's length is counted as it is written
    (``grow``, :class:`_Writer`).

    Returns:
        The JSON, or None past ``room``.

    Raises:
        _Exact: A text this does not read whole (the caster's, as before).
        DoorQueryFailure: A whole number past the node's integer-digit limit (:func:`_json_integer_digits`).
    """
    writer = _Writer(room, b'', grow, allowance=len(raw))
    stack: List[Any] = []
    pos = 0
    with memoryview(raw) as text:
        end = len(text)
        while True:
            found = _JSON_TOKEN_BYTES.match(text, pos)
            if found is None:
                break
            pos = found.end()
            string, whole, tail, mark, word = found.groups()
            found = None
            top = stack[-1] if stack else None
            if string is not None:
                if top is not None and top.__class__ is _JsonObject and top.key_next:
                    key = string[1:-1]
                    if not top.members:
                        top.first = key
                    elif key != top.first:
                        top.same = False
                    top.members += 1
                    top.key_next = False
                piece = string
            elif whole is not None:
                if tail:
                    piece = _float_json((whole + tail).decode('ascii')).encode('ascii')
                else:
                    _json_integer_digits(whole)
                    piece = b'0' if whole == b'-0' else whole
            elif mark is not None:
                if mark == b'{':
                    stack.append(_JsonObject(writer.slot()))
                elif mark == b'[':
                    stack.append(None)
                elif mark in (b'}', b']'):
                    if not stack:
                        raise _Exact()
                    closing = stack.pop()
                    if closing.__class__ is _JsonObject:
                        if closing.members and closing.same and closing.first in _ESCAPED_KEYS_BYTES:
                            if not writer.fill(closing.slot, b'{"$object":') or not writer.put(b'}}'):
                                return None  # type: ignore[return-value]
                            continue
                        writer.close(closing.slot)
                elif mark == b',' and top is not None and top.__class__ is _JsonObject:
                    top.key_next = True
                piece = mark
            else:
                piece = word
            string = None
            if not writer.put(piece):
                return None  # type: ignore[return-value]
            piece = None
        if stack or _JSON_SPACE_BYTES.match(text, pos).end() != end or not writer.size:
            raise _Exact()
    return writer.text()


def _json_json_owned(
    cell: List[Any], room: int, unique: bool, grow: Optional[Callable[[int], None]] = None
) -> Optional[Any]:
    """
    A json or jsonb value from the UTF-8 bytes in ``cell`` (a chunked row's column, which it takes).

    Its escapes all json's own: from its bytes (:func:`_json_json_bytes`).
    Any other (a json text holding ``\\u00e9`` or ``\\/`` as the node wrote
    it): read as a str and written as before (:func:`_json_json`), its cost
    at most :func:`~.charge.json_text_cost` of its bytes' shape, counted
    first (``grow``) beyond the column's charge. A text neither reads whole
    is put back in ``cell`` as a str and :class:`_Exact` raised, for the
    caster.
    """
    raw = cell.pop()
    if _JSON_CANONICAL.fullmatch(raw) is not None:
        try:
            return _json_json_bytes(raw, room, grow)
        except _Exact:
            cell.append(raw)
            raise
    length = len(raw)
    chars, width_in, width_out = _utf8_shape(raw)
    if grow is not None:
        grow(max(0, json_text_cost(length, chars, width_in, width_out) - int(CHARGE_JSON * length)))
    text = str(raw, 'utf-8')
    del raw
    cell.append(text)
    # What it grows past its length is held as two strs of its widest character and their UTF-8 bytes
    written = _json_json(text, room, unique, grow, allowance=length, rate=2 * width_out + 1)
    cell.clear()
    return written


# ---- Arrays ------------------------------------------------------------------------------------------------------

#: One token of an array's text as psycopg2's array parser reads it: a quoted element (its body, each backslash
#: escaping the character after it), a brace or a comma, or an unquoted element (``NULL`` is NULL).
_ARRAY_TOKEN = re.compile(r'"((?:[^"\\]++|\\.)*+)"|([{},])|([^{},"]++)', re.S)

#: A backslash escape inside a quoted array element, and its unescape.
_ARRAY_ESCAPE = re.compile(r'\\(.)', re.S)

#: An int, int8, int2 or oid array's text, whole: braces, commas, NULL and integers as PostgreSQL writes them.
_INT_ARRAY = re.compile('(?:[{},]|NULL|0|-?[1-9][0-9]*+)*+')

#: A bool array's text, whole: braces, commas, NULL, t and f.
_BOOL_ARRAY = re.compile('(?:[{},]|NULL|[tf])*+')

#: An array's braces as the JSON's brackets.
_BRACKETS = str.maketrans('{}', '[]')

#: The base types whose psycopg2 caster reads ``infinity`` as a value only on its own, never as an array's element
#: (quoted or not, it fails to parse there): such an array is the array caster's, which refuses it as it did.
_INFINITY_REFUSED = frozenset(('DATE', 'DATETIME', 'DATETIMETZ'))

#: psycopg2's casters' names as SQL names a refusal gives; any other is its caster's, lower-cased.
_CAST_TYPES = {
    'DATE': 'date',
    'DATETIME': 'timestamp',
    'DATETIMETZ': 'timestamptz',
    'TIME': 'time',
    'INTERVAL': 'interval',
}


def _unrepresentable(exc: BaseException, column: Any, plan: Any) -> Optional[DoorQueryFailure]:
    """
    A value Python's date, datetime or timedelta cannot hold, refused in the door's words naming its column and type.

    psycopg2's casters raise ``ValueError('year -4713 is out of range')`` for a
    BC date or timestamp (and one past 9999) and ``OverflowError`` for an
    interval past what a timedelta holds: Python's words. Still refused, as
    on develop, no value changed; ``infinity`` stays as it was.

    Args:
        exc: What shaping the value raised.
        column: The column's name.
        plan: Its :class:`_Plan` (an array's element names the type).

    Returns:
        The failure, or None for any other error (raised as it was).
    """
    if not isinstance(exc, OverflowError) and not re.fullmatch(r'year -?\d+ is out of range', str(exc)):
        return None
    element = plan.element if getattr(plan, 'family', '') == 'array' else None
    name = getattr((element or plan).caster, 'name', '') or 'value'
    sql = _CAST_TYPES.get(name, name.lower()) + ('[]' if element is not None else '')
    return DoorQueryFailure(
        KIND_QUERY,
        f'Column "{column}" ({sql}) holds a value outside what the reply can carry (a date or timestamp before year 1 '
        f'or after 9999, or an interval of more than 999,999,999 days): nothing was returned. Read it as text '
        f'("{column}"::text) to see it.',
    )


def _array_slices(text: str, start: int) -> Iterator[str]:
    """An array's text from ``start`` in slices of about :data:`_ARRAY_SLICE`, each cut just after a comma."""
    end = len(text)
    while start < end:
        cut = min(end, start + _ARRAY_SLICE)
        if cut < end:
            comma = text.rfind(',', start, cut)
            cut = comma + 1 if comma >= start else cut
        yield text[start:cut]
        start = cut


def _array_json(text: str, room: int, plan: '_Plan', cursor: Any) -> Optional[str]:
    """
    An array as the codec writes the list psycopg2's array caster builds: JSON lists, from the text.

    Every dimension and NULL element as psycopg2's parser reads them (its
    bounds, ``[1:2]=``, dropped as psycopg2 drops them), each element written
    by the element's own shaper (:attr:`_Plan.element`) from its text, one
    at a time; an int or bool array whole a slice at a time (its text is
    its JSON but for the brackets and null). Nothing is kept per element:
    the output, and one slice of pieces. None past ``room``.
    """
    start = 0
    if text[:1] == '[':
        # psycopg2 drops one bounds decoration, ``[1:2]=``; two (a 2-D array's) it refuses: the caster's
        close = text.find(']')
        if close < 0 or text[close + 1 : close + 2] != '=':
            raise _Exact()
        start = close + 2
    element = plan.element
    if element is None:
        raise _Exact()
    writer = _Writer(room)
    # Step 1: an int or bool array: its text is its JSON, the brackets and null aside; checked a slice at a time
    if element.family in ('int', 'bool'):
        form = _INT_ARRAY if element.family == 'int' else _BOOL_ARRAY
        for piece in _array_slices(text, start):
            if form.fullmatch(piece) is None:
                raise _Exact()
            piece = piece.translate(_BRACKETS).replace('NULL', 'null')
            if element.family == 'bool':
                piece = piece.replace('t', 'true').replace('f', 'false')
            if not writer.put(piece):
                return None
        return writer.text()
    # Step 2: any other: token by token
    scan = _ARRAY_TOKEN.scanner(text, start)
    depth = 0
    read = start
    while True:
        found = scan.match()
        if found is None:
            break
        read = found.end()
        quoted, mark, bare = found.groups()
        if mark is not None:
            depth += 1 if mark == '{' else -1 if mark == '}' else 0
            piece = '[' if mark == '{' else ']' if mark == '}' else ','
        elif bare is not None and bare == 'NULL':
            piece = 'null'
        else:
            value = bare if bare is not None else _ARRAY_ESCAPE.sub(r'\1', quoted) if '\\' in quoted else quoted
            if element.family == 'cast' and value in ('infinity', '-infinity'):
                if getattr(element.caster, 'name', None) in _INFINITY_REFUSED:
                    raise _Exact()
            piece = element.json(value, writer.room - writer.size, cursor)
            if piece is None:
                return None
        if not writer.put(piece):
            return None
    if depth or read != len(text) or not writer.size:
        raise _Exact()
    return writer.text()


# ---- Each column's plan -----------------------------------------------------------------------------------------

#: The shaper each of psycopg2's own casters gets, by the caster's name: how its text becomes the JSON of the value
#: psycopg2 would build, through the codec. ``cast``: the caster's own value, through the codec, one value at a time
#: (a date, a time, a timestamp, an interval, a range: each one small object, exact by construction).
_SCALAR_FAMILIES: Dict[str, str] = {
    'BOOLEAN': 'bool',
    'INTEGER': 'int',
    'LONGINTEGER': 'int',
    'ROWID': 'int',
    'FLOAT': 'float',
    'DECIMAL': 'decimal',
    'STRING': 'text',
    'UNKNOWN': 'text',
    'BINARY': 'bytea',
    'JSON': 'json',
    'JSONB': 'jsonb',
    'UUID': 'uuid',
    'HSTORE': 'hstore',
    'DATE': 'cast',
    'TIME': 'cast',
    'DATETIME': 'cast',
    'DATETIMETZ': 'cast',
    'INTERVAL': 'cast',
}

#: Each array caster of psycopg2's, by name, and its element: a family above, or the base type whose caster reads
#: each element (``cast``).
_ARRAY_ELEMENTS: Dict[str, Any] = {
    'BOOLEANARRAY': 'BOOLEAN',
    'BINARYARRAY': 'BINARY',
    'STRINGARRAY': 'STRING',
    'INETARRAY': 'STRING',
    'CIDRARRAY': 'STRING',
    'MACADDRARRAY': 'STRING',
    'INTEGERARRAY': 'INTEGER',
    'LONGINTEGERARRAY': 'LONGINTEGER',
    'ROWIDARRAY': 'ROWID',
    'FLOATARRAY': 'FLOAT',
    'DECIMALARRAY': 'DECIMAL',
    'JSONARRAY': 'JSON',
    'JSONBARRAY': 'JSONB',
    'UUID[]': 'UUID',
    'HSTOREARRAY': 'HSTORE',
    'DATEARRAY': 1082,
    'TIMEARRAY': 1083,
    'DATETIMEARRAY': 1114,
    'DATETIMETZARRAY': 1184,
    'INTERVALARRAY': 1186,
}

#: The ranges psycopg2 registers (int4range, numrange, tsrange, tstzrange, daterange, int8range), each its caster's
#: value through the codec; and each range's array, by OID, with its range.
_RANGE_OIDS = frozenset((3904, 3906, 3908, 3910, 3912, 3926))
_RANGE_ARRAYS = {3905: 3904, 3907: 3906, 3909: 3908, 3911: 3910, 3913: 3912, 3927: 3926}

#: uuid and uuid[] by OID, whatever their casters are named (SQLAlchemy registers psycopg2's on each connection).
_UUID_OID, _UUID_ARRAY_OID = 2950, 2951


class _Plan:
    """
    How one column's values are written from their text: the family of its type, and its caster.

    Attributes:
        family: ``int``, ``float``, ``bool``, ``decimal``, ``text``, ``bytea``, ``json``, ``jsonb``, ``uuid``,
            ``hstore``, ``cast`` (the caster's value through the codec), ``array`` (:attr:`element` each element),
            or ``caster`` (a type with no shaper: its caster, at most :data:`CASTER_TEXT_MAX` of text).
        caster: psycopg2's caster for the type (None for a type it has none for: its text is a str).
        element: An array's element plan.
    """

    __slots__ = ('family', 'caster', 'element')

    def __init__(self, family: str, caster: Any, element: Optional['_Plan'] = None) -> None:
        """The plan."""
        self.family = family
        self.caster = caster
        self.element = element

    def json(self, text: str, room: int, cursor: Any, grow: Optional[Callable[[int], None]] = None) -> Any:
        """
        One value's reply JSON from its text, or None past ``room`` (the room left in the row).

        Any text its shaper does not take as it stands (:class:`_Exact`) is
        the caster's value through the codec, as psycopg2 would have built
        it: the same bytes, or the same refusal, as before. With ``grow``
        (a whole row's value, the gate's reservation its charge), a large
        text or json is written with its cost beyond that reservation counted
        first: a text as UTF-8 bytes (:func:`_text_json_str`), a
        json through :func:`_json_json_large`.
        """
        family = self.family
        large = grow is not None and text.__class__ is str and len(text) >= _LARGE_TEXT
        try:
            if family == 'text' and large:
                return _text_json_str(text, room, grow)
            if family in ('json', 'jsonb') and large:
                assert grow is not None
                return _json_json_large(text, room, family == 'jsonb', grow)
            if family == 'text':
                found = _text_json(text, room)
                if found is None:
                    return None
                written = found
            elif family == 'int':
                written = _int_json(text)
            elif family == 'float':
                written = _float_json(text)
            elif family == 'bool':
                written = _bool_json(text)
            elif family == 'decimal':
                written = _decimal_json(text)
            elif family == 'bytea':
                # A chunked row's bytea arrives as the hex text's bytes: written as UTF-8 bytes, no str made
                if text.__class__ is not str:
                    return _bytea_json_bytes(text, room)  # type: ignore[return-value]
                return _bytea_json(text, room)
            elif family in ('json', 'jsonb'):
                return _json_json(text, room, family == 'jsonb')
            elif family == 'array':
                return _array_json(text, room, self, cursor)
            elif family == 'hstore':
                return _hstore_json(text, room)
            elif family == 'uuid':
                written = _uuid_json(text)
            elif family == 'caster' and len(text) > CASTER_TEXT_MAX:
                return None
            else:
                written = _value_json(self.caster(text, cursor))
        except _Exact:
            written = self.exact(text, room, cursor)
        return written if _utf8_len(written) <= room else None

    def exact(self, text: Any, room: int, cursor: Any) -> str:
        """
        A text its shaper does not take as it stands: the caster's value through the codec (the same bytes, or refusal).

        Raises:
            DoorQueryFailure: A json text past :data:`CASTER_TEXT_MAX`.
        """
        del room
        # A column's text as bytes (a bytea's escape output format, a large json's): the caster reads the str it is
        if text.__class__ is not str:
            text = str(text, 'utf-8')
        # The caster parses the whole text, json's at many times its size: never past CASTER_TEXT_MAX
        family_of_json = self._json_family()
        if family_of_json is not None and len(text) > CASTER_TEXT_MAX:
            raise _json_too_large(family_of_json) from None
        return _value_json(self.caster(text, cursor))

    def _json_family(self) -> Optional[str]:
        """``json`` or ``jsonb`` for a json column or an array of them, else None."""
        if self.family in ('json', 'jsonb'):
            return self.family
        element = self.element
        if self.family == 'array' and element is not None and element.family in ('json', 'jsonb'):
            return element.family
        return None


#: The plan of a value with no caster (psycopg2's str).
_TEXT_PLAN = _Plan('text', None)

#: The families whose values a chunked row answers as their UTF-8 bytes, written to JSON from them.
_BYTES_FAMILIES = frozenset(('text', 'json', 'jsonb'))


def _plan(oid: Any, caster: Any, casters: Dict[int, Any]) -> _Plan:
    """
    A column's plan from its type OID and the caster psycopg2 would use (the connection's own before the global).

    None for a caster: the text, as psycopg2 gives a type it has no caster
    for. An array's element plan from its caster's name (or a range's
    array's range); a caster the door has no shaper for: ``caster``.
    """
    if caster is None:
        return _TEXT_PLAN
    name = getattr(caster, 'name', None)
    if oid == _UUID_OID:
        return _Plan('uuid', caster)
    if oid in _RANGE_OIDS:
        return _Plan('cast', caster)
    base: Any = None
    if oid == _UUID_ARRAY_OID:
        base = 'UUID'
    elif oid in _RANGE_ARRAYS:
        base = _RANGE_ARRAYS[oid]
    elif name in _ARRAY_ELEMENTS:
        base = _ARRAY_ELEMENTS[name]
    if base is not None:
        if isinstance(base, int):
            found = casters.get(base)
            family = 'cast'
        else:
            found = next((item for item in casters.values() if getattr(item, 'name', None) == base), None)
            family = _SCALAR_FAMILIES[base]
        if found is not None:
            return _Plan('array', caster, _Plan(family, found))
        return _Plan('caster', caster)
    family = _SCALAR_FAMILIES.get(name) if name is not None else None
    return _Plan(family or 'caster', caster)


def _flag(value: Any) -> bool:
    """A guard's boolean column, read raw (``'t'``) or converted (True)."""
    return value is True or value == 't'


def _number(value: Any) -> Optional[int]:
    """
    A guard's integer column, read raw (its text) or converted; None for NULL.

    Raises:
        _PartsBroken: A value that is not a whole number ('', '1.0', any other text): no guard of this door's
            sent it (a node forging the guard's columns), so the cursor is gone.
    """
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        raise _PartsBroken() from None


# ==== Chunked rows =============================================
#
# The door's own cursor and a node's DECLARE read their rows under the chunk guard (statements.chunk_guard): no
# window, so the server holds one row, never rows ahead. A row up to _CHUNK_BYTES comes whole; a larger one (up to
# the cap) comes as parts of its columns' texts, joined here, each column's text then written by its plan (_Plan).

#: A chunked row's part, in bytes, and the largest row (as the guard sizes it) sent whole.
_CHUNK_BYTES = 32768

#: The most rows on the wire one FETCH of a chunk-guarded result asks for (fewer for a very wide row).
_CHUNK_FETCH = 1000

#: The type OID of bpchar: its cast to text drops the padding its output carries, so the guard sizes it as itself.
_BPCHAR_OID = 1042


def _padded(types: List[Any]) -> List[int]:
    """The positions of a query's bpchar columns, by the describe's types."""
    return [position for position, oid in enumerate(types) if oid == _BPCHAR_OID]


def _base64_bytes(size: int) -> int:
    """The length of PostgreSQL's ``encode(..., 'base64')`` of ``size`` bytes: 4 per 3, and a newline every 76."""
    text = 4 * ((size + 2) // 3)
    return text + max(0, text - 1) // 76


def _chunk_row_wire(count: int) -> int:
    """
    The most WIRE bytes one row of a chunk-guarded result of ``count`` columns takes (what libpq holds of it).

    A whole row's text (at most :data:`_CHUNK_BYTES` as the guard sizes it:
    each column's text cast is at least as long as its output, and a bpchar
    is sized padded) or one part (:data:`_CHUNK_BYTES` bytes as base64,
    :func:`_base64_bytes`); plus PostgreSQL's framing (a DataRow's 7 bytes
    and 4 a column, the query's and the guard's five) and the guard's own
    values (the flag and the part numbers, 32 bytes; a first part's column
    lengths, 21 bytes a column).
    """
    return max(_CHUNK_BYTES, _base64_bytes(_CHUNK_BYTES)) + 7 + 4 * (count + 5) + 32 + 21 * count


def _chunk_fetch_rows(count: int) -> int:
    """The rows one FETCH of a chunk-guarded result of ``count`` columns may ask for, its WIRE bytes within the cap."""
    return max(1, min(_CHUNK_FETCH, MAX_RESULT_BYTES // _chunk_row_wire(count)))


#: The wire bytes one FETCH the door sizes is aimed at: each batch asks for no more rows than
#: this holds at the largest row seen so far, and no more than the session's work_mem holds (_Sizes): the door takes
#: the smaller, so a node's ``SET LOCAL work_mem = '2GB'`` no longer widens the door's batch (work_mem itself stays
#: the node's own, not bound, as on develop). 1 MiB: a batch of small rows is still hundreds of rows a round trip,
#: and the transient cost of reading one batch (its PGresult, psycopg2's strings, the rows' reply JSON) stays a few
#: MiB whatever the session allows.
BATCH_WIRE_BYTES = 1024 * 1024

#: The wire framing one row of an unguarded statement may add beside its values' text, at most: a DataRow's 7
#: bytes and 4 a column of PostgreSQL's widest row (1,664 columns). What a one-row FETCH is armed with beside the
#: reply bytes left (DatabaseBackend._arm), so the gate never cuts a row the reply's own check would take.
_ROW_FRAMES_MAX = 7 + 4 * 1664

#: The framing allowed a row of a statement whose columns are not known before it runs (a RETURNING wrapper's, a
#: utility's): 16 columns' and the RETURNING guard's two (stated: a row of many more tiny columns within a few
#: kilobytes of the cap may meet the gate's bound before the reply's).
_ROW_FRAMES_PLAIN = 7 + 4 * 18 + 48


def _framed(frames: int) -> int:
    """The reply bytes ``frames`` wire bytes stand for at the gate's 1.5 wire bytes a reply byte, rounded up."""
    return -(-2 * frames // 3)


#: The share of work_mem a FETCH's result is sized to: PostgreSQL's tuplestore counts each tuple's allocation and
#: its array of tuples, beside the tuples.
_WORK_MEM_SHARE = 0.75

#: work_mem when the session's is not known: PostgreSQL's default.
_DEFAULT_WORK_MEM = 4 * 1024 * 1024

#: ``SHOW work_mem``'s units.
_WORK_MEM_UNITS = {'kb': 1024, 'mb': 1024**2, 'gb': 1024**3, 'tb': 1024**4}

#: The statement that reads the session's work_mem, once a connection.
_SHOW_WORK_MEM = 'SHOW work_mem'


def _work_mem_bytes(shown: Any) -> int:
    """``SHOW work_mem``'s text in bytes (``4MB``, ``65536kB``; a bare number is kB); the default when unknown."""
    found = re.fullmatch(r'\s*(\d+)\s*([kKmMgGtT][bB])?\s*', str(shown or ''))
    if found is None:
        return _DEFAULT_WORK_MEM
    return int(found.group(1)) * _WORK_MEM_UNITS[(found.group(2) or 'kB').lower()]


def _tuple_bytes(text: int, count: int) -> int:
    """
    The most a row the guard sizes at ``text`` bytes takes in a FETCH's result store, PostgreSQL's tuplestore.

    Its binary form is at most four times its text (an int8 or float8 array
    of one-digit elements: two bytes of text, eight of binary), plus each
    column's header and alignment, the guard's six included; a tuple up to
    8 KiB takes a power-of-two allocation, up to twice its size.
    """
    binary = 4 * text + 16 * (count + 6) + 32
    return 2 * binary if binary <= 8192 else binary + 16


class _Sizes:
    """
    What one cursor's rows have shown of their size, so each FETCH's result stays under work_mem.

    And within :data:`BATCH_WIRE_BYTES` on the wire: each
    FETCH asks for the smaller of the two, so the work_mem a node sets for
    its own session never widens the door's batch.

    PostgreSQL runs FETCH as a utility statement: its whole result goes into
    the portal's store, under work_mem, and spills to a temp file past it.
    So a chunk-guarded FETCH asks for no more rows on the wire than the
    session's work_mem holds (:data:`_WORK_MEM_SHARE` of it) at the largest
    row seen so far: a whole row at :func:`_tuple_bytes` of its size, a part
    at its base64 and framing. One row before any is seen: the cursor's
    first FETCH, which also starts the query's own operators at the node's
    work_mem. The residual: the one FETCH that meets a row larger than any
    before it may spill, by at most that FETCH's bytes (no more than the cap
    on the wire). So the door's FETCH never spills more than develop's own
    FETCH would for the same node FETCH: develop's FETCH n over big rows
    keeps n whole rows in the portal's store (n times the row size, spilled
    past work_mem); the door's stays under work_mem but for that one FETCH,
    which holds no more rows than the node asked for, each a part of its row
    or the row itself.

    Attributes:
        count: The query's columns.
        work_mem: The session's work_mem, bytes (None: the default).
        largest: The largest whole row seen, by the guard's size (None: none yet).
        parts: Whether a part of a chunked row was seen.
    """

    def __init__(self, count: int, work_mem: Optional[int] = None) -> None:
        """No row seen."""
        self.count = count
        self.work_mem = work_mem
        self.largest: Optional[int] = None
        self.parts = False

    def seen(self, size: Any) -> None:
        """A whole row, by the guard's size of it."""
        size = _number(size)
        if size is not None and (self.largest is None or size > self.largest):
            self.largest = size

    def budget(self) -> int:
        """The bytes of a FETCH's result: the share of work_mem."""
        return int((self.work_mem or _DEFAULT_WORK_MEM) * _WORK_MEM_SHARE)

    def rows(self) -> int:
        """
        The rows on the wire the next FETCH may ask for; one before any is seen.

        The smaller of: its result under work_mem, and its wire bytes within
        :data:`BATCH_WIRE_BYTES`, each at the largest row (or part) seen.
        """
        per_row = wire = 0
        if self.largest is not None:
            per_row = _tuple_bytes(self.largest, self.count)
            wire = self.largest + 7 + 4 * (self.count + 6) + 32
        if self.parts:
            per_row = max(per_row, _base64_bytes(_CHUNK_BYTES) + 16 * (self.count + 6) + 48)
            wire = max(wire, _chunk_row_wire(self.count))
        if not per_row:
            return 1
        return max(1, min(self.budget() // per_row, BATCH_WIRE_BYTES // wire))

    def rows_for(self, size: int) -> int:
        """The rows a FETCH may ask for when its largest row so far took ``size`` bytes (a read's, unchunked)."""
        return max(1, min(self.budget() // _tuple_bytes(size, self.count), BATCH_WIRE_BYTES // max(1, size)))


#: A row on the wire that is a part of a chunked row not yet whole: the reader returns no row for it.
_PARTIAL = object()

#: A row passed over (a MOVE's, the rows before a FETCH ABSOLUTE or RELATIVE): counted, never joined or converted.
_PASSED = object()


class _PartsBroken(Exception):
    """A chunked row's parts came out of order or did not join: the cursor's position is not a row's."""


#: The longest text the guard's column lengths (``rr_lens``, int8[]) may be: one length a column, at most
#: PostgreSQL's 1,664 columns, each at most the cap's digits or ``-1``, with its comma, and the braces. A longer one
#: is no guard's of this door (a node forging the guard's columns): refused before it is parsed.
_MAX_LENGTHS_TEXT = 1664 * (len(str(MAX_RESULT_BYTES)) + 1) + 2


def _lengths(value: Any) -> List[int]:
    """
    The guard's column lengths (int8[]), read raw (``{12,-1}``) or converted.

    Raises:
        _PartsBroken: A text longer than :data:`_MAX_LENGTHS_TEXT`, or lengths that are not whole numbers.
    """
    try:
        if isinstance(value, str):
            if len(value) > _MAX_LENGTHS_TEXT:
                raise _PartsBroken()
            inner = value.strip('{}')
            return [int(item) for item in inner.split(',')] if inner else []
        return [int(item) for item in value]
    except (TypeError, ValueError):
        raise _PartsBroken() from None


class _Parts:
    """
    The parts of the one chunked row being read: at most one row's text, never more.

    Passing over (``keep`` False, or :meth:`discard` for the row being read):
    each part is counted and dropped, nothing decoded or joined, so the
    memory is one part's.

    Attributes:
        parts: The parts of the row being joined (0: none).
        got: The parts read of it.
        keep: Whether the rows it starts are joined (False: passed over).
        held: The bytes of the parts held to be joined: what the door settles its gate's reservation to beside
            what it keeps.
    """

    def __init__(self, keep: bool = True) -> None:
        """No row being joined."""
        self.parts = 0
        self.got = 0
        self.keep = keep
        self.held = 0
        #: What the row being joined reserved in the byte pool at its first part, given to it once whole
        self.charge = 0
        self._joining = keep
        self._lengths: List[int] = []
        # Each column's buffer (None for a NULL), the size the guard declares it (one buffer for the row
        # stayed alive while any column of it was unwritten), the column being filled, and where in it
        self._columns: List[Optional[bytearray]] = []
        self._column = 0
        self._column_at = 0
        self._total = 0
        self._at = 0

    @property
    def open(self) -> bool:
        """Whether a row is half read (the cursor stands inside it)."""
        return self.got < self.parts

    @property
    def left(self) -> int:
        """The parts of the row still to read."""
        return self.parts - self.got

    def discard(self) -> None:
        """Pass over the rest of the row being read (its overflow is raised once it is read)."""
        self._joining = False
        self._columns = []
        self.held = 0

    def add(
        self,
        part: int,
        parts: Any,
        lengths: Any,
        chunk: Any,
        raw: Optional[Set[int]] = None,
        on_start: Optional[Callable[[List[int]], None]] = None,
        utf8: Optional[Set[int]] = None,
        on_wide: Optional[Callable[[int, bytearray], None]] = None,
    ) -> Any:
        """
        One part; once the row is whole, its columns' texts (None for a NULL column), or :data:`_PASSED`.

        None while the row is not whole. The parts are written into one
        buffer a column, each the size the guard's lengths declare it,
        allocated at the first part, so a row is never held as its parts and
        their join at once, and a column's buffer goes once it is
        written to the reply, whatever the row's other columns.

        Args:
            part: The part's number (1 first).
            parts: The row's parts.
            lengths: The guard's column lengths (the first part's).
            chunk: The part's bytes, base64.
            raw: The positions of columns whose text is answered as its bytes (the column's own buffer, a
                bytearray), not a str: a bytea's hex, written to JSON from its bytes (:func:`_bytea_json_owned`).
            on_start: Called at a kept row's first part with its column lengths, before its buffer is allocated:
                the door reserves the row's cost there; it may raise to refuse the row.
            utf8: The positions of columns answered as their bytes too, once checked to be UTF-8 as a str of
                them is (a text's, json's or jsonb's), written to JSON from its bytes.
            on_wide: Called with a column's position and its buffer, once the row is whole, for each column read
                as a str whose bytes are not all ASCII, before its str is made: CPython holds such a str at 2 or 4
                bytes a character, past what the row's first part charged; the door reserves the rest there, and
                may raise to refuse the row.

        Raises:
            _PartsBroken: A part out of order, texts that do not add up to the lengths, or a guard column no guard
                of this door's sends (a part count that is no whole number, a part that is no base64, texts that
                are no UTF-8, lengths past the parts or the cap: a node forging the guard's columns).
        """
        try:
            return self._add(part, parts, lengths, chunk, raw, on_start, utf8, on_wide)
        except (TypeError, ValueError):
            # binascii.Error and UnicodeDecodeError are ValueErrors
            self._columns, self.held = [], 0
            raise _PartsBroken() from None

    def _add(
        self,
        part: int,
        parts: Any,
        lengths: Any,
        chunk: Any,
        raw: Optional[Set[int]],
        on_start: Optional[Callable[[List[int]], None]],
        utf8: Optional[Set[int]] = None,
        on_wide: Optional[Callable[[int, bytearray], None]] = None,
    ) -> Any:
        """:meth:`add`, raising what a forged column raises (the caller turns it into :class:`_PartsBroken`)."""
        if part == 1:
            if self.open:
                raise _PartsBroken()
            self.parts, self.got, self._joining = int(parts), 0, self.keep
            self._lengths, self._columns, self._at, self.held = (_lengths(lengths) if self.keep else []), [], 0, 0
            if self._joining:
                # The row's bytes as the guard declares them: never past what its parts can carry, nor the cap
                total = sum(length for length in self._lengths if length > 0)
                if total > MAX_RESULT_BYTES or total > max(0, self.parts) * _CHUNK_BYTES:
                    raise _PartsBroken()
                if on_start is not None:
                    on_start(self._lengths)
                self._columns = [bytearray(length) if length >= 0 else None for length in self._lengths]
                self._column, self._column_at, self._total = 0, 0, total
                self.held = total
        elif not self.open or part != self.got + 1:
            raise _PartsBroken()
        if self._joining:
            piece = binascii.a2b_base64(chunk or '')
            end = self._at + len(piece)
            if end > self._total:
                raise _PartsBroken()
            self._fill(piece)
            self._at = end
            del piece
        self.got += 1
        if self.got < self.parts:
            return None
        self.parts = self.got = 0
        self.held = 0
        if not self._joining:
            return _PASSED
        columns, self._columns = self._columns, []
        if self._at != self._total:
            raise _PartsBroken()
        texts: List[Any] = []
        for position in range(len(columns)):
            column = columns[position]
            columns[position] = None
            if column is None:
                texts.append(None)
            elif raw is not None and position in raw:
                texts.append(column)
            elif utf8 is not None and position in utf8:
                _check_utf8(column)
                texts.append(column)
            else:
                if on_wide is not None and not column.isascii():
                    # A character past ASCII makes the whole str 2 or 4 bytes a character (a scan, no copy):
                    # what it holds past the row's charge is reserved before it is made
                    on_wide(position, column)
                # Each column's buffer goes as soon as its str is made
                texts.append(str(column, 'utf-8'))
            column = None
        return texts

    def _fill(self, piece: bytes) -> None:
        """A part's bytes into the columns' buffers, in order, from where the last part ended (the total checked)."""
        columns = self._columns
        with memoryview(piece) as view:
            done = 0
            while done < len(view):
                column = columns[self._column]
                if column is None or self._column_at >= len(column):
                    self._column, self._column_at = self._column + 1, 0
                    continue
                take = min(len(column) - self._column_at, len(view) - done)
                # Through a memoryview: a bytearray's slice assignment from a view copies it first
                with memoryview(column) as target:
                    target[self._column_at : self._column_at + take] = view[done : done + take]
                self._column_at += take
                done += take


#: How a reader reads a result: as it is; under the cumulative null guard (the flag last); under the RETURNING guard
#: (the row's size, then the running size); under the chunk guard (the flag, the part, the parts, the lengths, the
#: part's bytes and the row's size).
_PLAIN, _FLAGGED, _RUNNING, _CHUNKED = 'plain', 'flagged', 'running', 'chunked'

#: The columns each kind of guard puts after the node's own.
_GUARD_WIDTH = {_PLAIN: 0, _FLAGGED: 1, _RUNNING: 2, _CHUNKED: 6}


class _Rows:
    """
    A PostgreSQL result read as the door reads every row, offered as the statement's own.

    Each row: the guard's columns stripped by position, a row the guard
    flagged (or whose running size passes the cap) read as
    :data:`_OVER_CAP`; otherwise its values as psycopg2 read them, every
    type it converts as its raw text. :meth:`encode` then writes the
    values as the reply's JSON, each column by its plan (:class:`_Plan`,
    decided once from the description). A chunk-guarded result's parts
    are joined (:class:`_Parts`) into each column's text; its rows are
    logical rows, one per source row. The columns are the node's own
    names (``names``, from the describe) or the result's.

    Attributes:
        emitted: The rows on the wire read (a chunked row's parts each count).
        ended: Whether a fetch came back short: the result is read to its end.
        fetch_rows: The rows on the wire one FETCH may ask for (:func:`_chunk_fetch_rows`).
        sizes: The sizes its rows have shown, for each FETCH's size (:class:`_Sizes`).
    """

    def __init__(
        self,
        result: Any,
        mode: str = _PLAIN,
        names: Optional[List[str]] = None,
        parts: Optional[_Parts] = None,
        sizes: Optional[_Sizes] = None,
        before_fetch: Optional[Callable[[int], None]] = None,
        after_fetch: Optional[Callable[[], None]] = None,
    ) -> None:
        """
        Read ``result`` in ``mode``.

        Args:
            result: The driver's result.
            mode: :data:`_PLAIN`, :data:`_FLAGGED`, :data:`_RUNNING` or :data:`_CHUNKED`.
            names: The node's column names, in order (a guarded query's columns are renamed by position).
            parts: The chunked row being joined, carried from the FETCH before (a node's cursor); else a new one.
                Its ``keep`` False: every row is passed over (:data:`_PASSED`), none joined.
            sizes: The cursor's sizes, carried from the FETCH before (a node's cursor); else new ones.
            before_fetch: Called before each read from the driver with the reply bytes its rows' framing stands
                for (:meth:`frames`): a server-side cursor's every FETCH (each round trip of a chunked fetch, the
                parts that finish a row among them) is then sent under the time left of its operation
                (:meth:`DatabaseBackend._pg_time_left`) and armed at the gate.
            after_fetch: Called after each read from the driver, before any row of it is read: the gate's flag
                is looked at there.
        """
        self._result = result
        self._mode = mode
        self._strip = _GUARD_WIDTH[mode]
        self._names = names
        self._before_fetch = before_fetch
        self._after_fetch = after_fetch
        self._parts = parts if parts is not None else _Parts()
        self.emitted = 0
        self.ended = False
        self._cursor = getattr(result, 'cursor', None)
        description = getattr(self._cursor, 'description', None)
        # Each column's plan, decided once from the result's types: the casters psycopg2 would have used, the
        # connection's own before the global ones (uuid, hstore). None (SQLite, a stand-in): every value as it is
        types = [column[1] for column in description][: len(description) - self._strip] if description else []
        casters: Dict[int, Any] = {}
        if types and self._cursor is not None:
            casters = {**_pg_casters(), **_connection_casters(self._cursor)}
        self._plans = [_plan(oid, casters.get(oid), casters) for oid in types]
        # A chunked row's bytea columns are answered as their hex text's bytes, written to JSON from them
        self._raw = {position for position, plan in enumerate(self._plans) if plan.family == 'bytea'}
        # And its text, json and jsonb columns as their UTF-8 bytes, written to JSON with no str of them
        self._utf8 = {position for position, plan in enumerate(self._plans) if plan.family in _BYTES_FAMILIES}
        count = len(types) if types else max(0, len(names or ()))
        self._count = count
        self.fetch_rows = _chunk_fetch_rows(count)
        self.sizes = sizes if sizes is not None else _Sizes(count)
        #: Called at a chunked row's first part with the row's cost (:func:`~.charge.row_charge`), before a byte of it
        #: is decoded: the door reserves it at the connection's gate, and may raise to refuse the row
        self.on_row: Optional[Callable[[int], None]] = None

    def _row_started(self, lengths: List[int]) -> None:
        """A kept chunked row's first part: its cost from the guard's lengths, by each column's family, reserved."""
        plans = self._plans
        charge = row_charge(
            (plans[position].family if position < len(plans) else None, length)
            for position, length in enumerate(lengths)
        )
        self._parts.charge = charge
        if self.on_row is not None:
            self.on_row(charge)

    def _row_widened(self, position: int, column: bytearray) -> None:
        """
        A joined chunked row's column about to be read as a str holding a character past ASCII: the rest reserved.

        Its first part charged it by its family's factor (an array, hstore or
        caster column at :data:`~.charge.CHARGE_JSON`), which holds for a str
        of one byte a character. One character past U+00FF makes CPython
        hold the whole str at 2 bytes a character, one past U+FFFF at 4, and
        what is written from it (an array's JSON: its pieces and their join)
        as wide. So before the str is made, what it may hold at most is
        counted from the buffer's bytes as a json value read as a str is
        (:func:`~.charge.json_text_cost` of :func:`_utf8_shape`), and the
        rest is reserved as escaping and growth are (:attr:`on_row`) and
        added to the row's charge. A row the pool cannot hold this for is
        refused in memory words before the str exists, never held
        under-counted.

        Args:
            position: The column's position.
            column: Its buffer (the row's UTF-8 text of it).
        """
        plans = self._plans
        family = plans[position].family if position < len(plans) else None
        length = len(column)
        chars, width_in, width_out = _utf8_shape(column)
        charged = int(FAMILY_FACTORS.get(family or 'text', CHARGE_JSON) * length)
        more = json_text_cost(length, chars, width_in, width_out) - charged
        if more <= 0:
            return
        if self.on_row is not None:
            self.on_row(more)
        self._parts.charge += more

    @property
    def parts(self) -> '_Parts':
        """The chunked row being joined: its bytes in progress are part of what the door holds."""
        return self._parts

    @property
    def chunked(self) -> bool:
        """Whether the result is chunk-guarded: read in FETCHes of :attr:`fetch_rows` rows on the wire."""
        return self._mode == _CHUNKED

    @property
    def returns_rows(self) -> bool:
        """Whether the statement returns rows."""
        return bool(self._result.returns_rows)

    @property
    def rowcount(self) -> Any:
        """The driver's row count."""
        return self._result.rowcount

    def keys(self) -> List[str]:
        """The node's own columns."""
        if self._names is not None:
            return list(self._names)
        keys = list(self._result.keys())
        return keys[: len(keys) - self._strip]

    def frames(self, rows: int) -> int:
        """
        The reply bytes ``rows`` rows' wire framing stands for beside their values: what a FETCH is armed with.

        Chunk-guarded: each row's whole wire size (:func:`_chunk_row_wire`):
        the guard bounds every row on the wire, so a batch the door sized is
        never cut by the gate, and the reply's own check decides as before.
        Under the null guard: a DataRow's framing and the flag. Any other:
        :data:`_ROW_FRAMES_MAX` a row.
        """
        if self._mode == _CHUNKED:
            return _framed(rows * _chunk_row_wire(self._count))
        if self._mode == _FLAGGED:
            return _framed(rows * (7 + 4 * (self._count + 1) + 8))
        return _framed(rows * _ROW_FRAMES_MAX)

    def fetchmany(self, size: int) -> List[Any]:
        """
        The next rows, each its values as read or :data:`_OVER_CAP`.

        Chunk-guarded: ``size`` rows on the wire, then, while a row is half
        read, its remaining parts (no more than :attr:`fetch_rows` a FETCH),
        so the rows returned are whole; none only at the result's end. Each
        read from the driver is preceded by ``before_fetch``
        and followed by ``after_fetch``.

        Raises:
            _PartsBroken: The result ended inside a row, or a row's parts did not join.
        """
        if self._mode != _CHUNKED:
            return [self._read(raw) for raw in self._fetch(size)]
        rows: List[Any] = []
        while True:
            batch = self._fetch(size)
            rows.extend(self._take(batch))
            if len(batch) < size:
                self.ended = True
                if self._parts.open:
                    raise _PartsBroken()
                return rows
            if not self._parts.open:
                return rows
            size = min(self._parts.left, self.fetch_rows, self.sizes.rows())

    def fetchall(self) -> List[Any]:
        """Every row left (a FETCH's, whose size the door chose); a chunked row half read stays in its parts."""
        if self._before_fetch is not None:
            self._before_fetch(self.frames(self.fetch_rows))
        batch = self._result.fetchall()
        if self._after_fetch is not None:
            self._after_fetch()
        if self._mode == _CHUNKED:
            return self._take(batch)
        return [self._read(raw) for raw in batch]

    def _fetch(self, size: int) -> List[Any]:
        """One read from the driver, bounded before (the time left, the gate's arm) and looked at after (the flag)."""
        if self._before_fetch is not None:
            self._before_fetch(self.frames(size))
        batch = self._result.fetchmany(size)
        if self._after_fetch is not None:
            self._after_fetch()
        return batch

    def _take(self, batch: List[Any]) -> List[Any]:
        self.emitted += len(batch)
        rows = []
        for raw in batch:
            row = self._read(raw)
            if row is not _PARTIAL:
                rows.append(row)
        return rows

    def _read(self, raw: Any) -> Any:
        if self._strip:
            mode = self._mode
            if mode == _CHUNKED:
                # A part of a chunked row; a whole row (or a flagged one) never comes inside another's parts. The
                # guard's own columns are read by their types: every type psycopg2 converts reaches the door as its
                # raw text, so rr_part is '0', never 0, and '0' is a whole row
                part = _number(raw[-5])
                if part is None:
                    # No guard of this door's sends rr_part NULL (a node forging the guard's columns): the cursor's
                    # position is no row's
                    raise _PartsBroken()
                if part:
                    self.sizes.parts = True
                    texts = self._parts.add(
                        part,
                        raw[-4],
                        raw[-3],
                        raw[-2],
                        raw=self._raw or None,
                        on_start=self._row_started,
                        utf8=self._utf8 or None,
                        on_wide=self._row_widened,
                    )
                    if texts is None:
                        return _PARTIAL
                    return texts if texts is _PASSED else self._from_texts(texts)
                if self._parts.open:
                    raise _PartsBroken()
                over = _flag(raw[-6])
                if not over:
                    self.sizes.seen(raw[-1])
                # Passing over: counted, nothing more done with it
                if not self._parts.keep:
                    return _PASSED
                if over:
                    return _OVER_CAP
            elif mode == _FLAGGED:
                if _flag(raw[-1]):
                    return _OVER_CAP
            else:
                total = _number(raw[-1])
                if total is not None and total > MAX_RESULT_BYTES:
                    return _OVER_CAP
            return tuple(raw[: len(raw) - self._strip])
        return tuple(raw)

    def _from_texts(self, texts: List[Any]) -> Any:
        """
        A joined chunked row: its columns' texts, as psycopg2 reads the wire's for a raw column.

        A :class:`_Charged` list, carrying the cost reserved at its first part,
        whose values :meth:`encode` lets go one by one as it writes
        them.
        """
        charge, self._parts.charge = self._parts.charge, 0
        if sum(len(text) for text in texts if text is not None) > MAX_RESULT_BYTES:
            return _OVER_CAP
        row = _Charged(texts)
        row.charge = charge
        return row

    def encode(self, values: Any, room: int) -> Optional[Tuple[_Frags, int]]:
        """
        A row's values as the reply's JSON, one fragment a value, and the bytes of the row as a list.

        Each text by its column's plan (:meth:`_Plan.json`; no plan: a str's
        JSON string), a NULL ``null``, any value psycopg2 converted itself
        through the codec (:func:`_value_json`); counted as it is written and
        stopped at ``room``: the same bytes as ``encode_value`` of the values
        psycopg2 would have built, written with json.

        Returns:
            The fragments and the bytes of ``[...]``; None past ``room``.
        """
        plans = self._plans
        cursor = self._cursor
        frags = _Frags()
        size = len(values) + 1 if values else 2
        if size > room:
            return None
        # A joined chunked row (_Charged) is this reader's own: each value is let go as it is written, so a value
        # is never held as its text, its JSON and its bytes at once
        owned = values.__class__ is _Charged
        for position in range(len(values)):
            value = values[position]
            if owned:
                values[position] = None
            if value is None:
                piece = b'null'
            else:
                plan = plans[position] if position < len(plans) else _TEXT_PLAN
                # A str is a text by its plan; a chunked row's bytea, text, json and jsonb come as their column's
                # bytes; any other value (a driver's own conversion: a bytea's memoryview among
                # them) goes through the codec
                if value.__class__ is str or (value.__class__ is bytearray and owned):
                    try:
                        if value.__class__ is bytearray:
                            # Handed over whole: the column's buffer goes once it is written
                            cell = [value]
                            value = None
                            text = self._owned_json(cell, plan, room - size, cursor, values)
                        else:
                            # A whole row's value (the gate reserved its row): a large one's cost counted first
                            text = plan.json(value, room - size, cursor, None if owned else self.on_row)
                    except (ValueError, OverflowError) as exc:
                        # A BC date or a huge interval, in the door's words (column, type)
                        failure = _unrepresentable(exc, (self.keys() + [''] * position)[position], plan)
                        if failure is None:
                            raise
                        raise failure from None
                    value = None
                    if text is None:
                        return None
                else:
                    text = _value_json(value)
                    value = None
                piece = text.encode('utf-8') if text.__class__ is str else text
                text = None
            size += len(piece)
            if size > room:
                return None
            frags.append(piece)
            piece = None
        return frags, size

    def _owned_json(self, cell: List[Any], plan: _Plan, room: int, cursor: Any, row: '_Charged') -> Any:
        """
        One column of a joined chunked row from its buffer in ``cell`` (taken): its reply JSON, or None past ``room``.

        A bytea from its hex (:func:`_bytea_json_owned`), a text
        (:func:`_text_json_owned`) and a json or jsonb
        (:func:`_json_json_owned`) from their UTF-8 bytes; what shaping one
        costs beyond the row's charge (escaping, growth) is reserved
        as the row's first part was (:attr:`on_row`) and added to the row's
        charge before the JSON is written. Any text its shaper does not take
        is the caster's, as before (:meth:`_Plan.exact`).
        """

        def grow(size: int) -> None:
            if size <= 0:
                return
            if self.on_row is not None:
                self.on_row(size)
            row.charge += size

        family = plan.family
        try:
            if family == 'bytea':
                return _bytea_json_owned(cell, room)
            if family == 'text':
                return _text_json_owned(cell, room, grow)
            if family in ('json', 'jsonb'):
                return _json_json_owned(cell, room, family == 'jsonb', grow)
        except _Exact:
            pass
        value = cell.pop()
        if family in ('bytea', 'json', 'jsonb'):
            written = plan.exact(value, room, cursor)
            return written if _utf8_len(written) <= room else None
        return plan.json(value, room, cursor)

    def close(self) -> None:
        """Close the driver's result."""
        self._result.close()


class _FetchedRows:
    """
    A node's FETCH, read whole by :meth:`DatabaseBackend._fetch` within the caps, offered as a result to collect.

    Attributes:
        columns: The cursor's own columns.
        rows: The rows, each already written as the reply's JSON, with its size: ``(fragments, bytes)``, as
            :meth:`_Rows.encode` gives them (:meth:`DatabaseBackend._keep`).
    """

    #: A FETCH always returns rows.
    returns_rows = True

    #: Its rows are shaped and sized already: :meth:`DatabaseBackend._collect` takes them as they are.
    shaped = True

    def __init__(self, columns: List[str], rows: List[Any]) -> None:
        """Hold the rows read."""
        self.columns = list(columns)
        self.rows = rows
        self.rowcount = len(rows)
        self._next = 0

    def keys(self) -> List[str]:
        """The cursor's own columns."""
        return list(self.columns)

    def fetchmany(self, size: int) -> List[Any]:
        """The next rows."""
        batch = self.rows[self._next : self._next + size]
        self._next += len(batch)
        return batch

    def close(self) -> None:
        """Nothing is held on the server."""


class _Moved:
    """A node's MOVE over a chunk-guarded cursor, moved in logical rows by the door: no rows, its count."""

    returns_rows = False

    def __init__(self, count: int) -> None:
        """The rows moved, as PostgreSQL's MOVE tag counts them."""
        self.rowcount = count

    def close(self) -> None:
        """Nothing is held."""


@dataclass
class _NodeCursor:
    """
    A cursor a node DECLAREd on execute through this handle.

    Attributes:
        guarded: Whether the door gave its query the chunk guard (not one that locks rows, may be simply
            updatable, is BINARY or SCROLL, or has no column).
        hold: WITH HOLD. PostgreSQL would keep it past its transaction, but the door clears the session before
            the COMMIT and at every unit's start, so it lives for its unit or transaction only, as the
            others do, and is forgotten when that ends (:meth:`DatabaseBackend._settle`).
        suffix: The guard's internal names' suffix: a FETCH's result is read as guarded only when its columns are
            exactly the guard's (a plpgsql CLOSE and OPEN can put another query under the same name).
        names: The query's own column names, by the describe.
        position: The logical rows the door has moved the cursor over (PostgreSQL's position, in source rows; one
            past the last once it ran off the end), for FETCH ABSOLUTE.
        ended: Whether a fetch ran off its end.
        sizes: The sizes its rows have shown, for each FETCH's size.
        verified: Whether the portal under its name is still the one the door declared, and no node statement has
            run since but a FETCH or MOVE of it: set once the door's DECLARE
            has read its identity (:attr:`created`), and again by a match of that identity re-read
            (:meth:`DatabaseBackend._verify`). A cursor cannot be swapped during its own FETCH ("cannot drop active
            portal"), so it stays verified across its own FETCHes and MOVEs, and its next FETCH asks for a batch
            at once. Cleared by :meth:`DatabaseBackend._unverify` before any other statement.
        created: pg_cursors.creation_time of the portal the door's DECLARE made (the start of that statement; a
            node cannot reproduce it on a portal it opens later): None when none was read.
        scrollable: pg_cursors.is_scrollable of it, read with it (a second signal; the door's is NO SCROLL).
    """

    guarded: bool
    hold: bool
    suffix: str = ''
    names: List[str] = field(default_factory=list)
    position: int = 0
    ended: bool = False
    sizes: Optional[_Sizes] = field(default=None, compare=False)
    verified: bool = False
    created: Any = field(default=None, compare=False)
    scrollable: Optional[bool] = field(default=None, compare=False)

    def guard_names(self) -> List[str]:
        """The columns a FETCH of the guarded cursor answers: the renamed ones, then the chunk guard's six."""
        return chunk_columns(len(self.names), self.suffix)


def _cursor_ref(name: str) -> str:
    """A cursor's name as PostgreSQL keys it, quoted, so the door's own FETCH and CLOSE name exactly that cursor."""
    return '"' + name.replace('"', '""') + '"'


def _signed_count(statement: Statement, index: int) -> Optional[int]:
    """The signed whole number at ``index`` (a FETCH's ABSOLUTE or RELATIVE count); None when there is none."""
    sign = 1
    if statement.punct(index) in ('+', '-'):
        sign = -1 if statement.punct(index) == '-' else 1
        index += 1
    if statement.kind(index) != NUMBER:
        return None
    start, end = statement.span(index)
    digits = statement.text[start:end].replace('_', '')
    try:
        return sign * (int(digits, 10) if digits.isdigit() else int(digits, 0))
    except ValueError:
        return None


def _logical_steps(statement: Statement, plan: Any, position: int) -> Optional[Tuple[int, Optional[int]]]:
    """
    A FETCH or MOVE on a guarded cursor as logical rows forward: (rows passed over, rows after).

    ``position`` is the cursor's logical position. A count or ALL forward:
    (0, the count; None for ALL). NEXT, a bare FORWARD, no direction: (0,
    1). FIRST, and ABSOLUTE n past the position: (n - position - 1, 1).
    RELATIVE n above 0: (n - 1, 1). None for every move that goes backward
    or stays where it is (PRIOR, LAST, BACKWARD, a count of 0, RELATIVE 0 or
    less, ABSOLUTE at or before the position, ABSOLUTE 0 or from the end):
    PostgreSQL refuses those on a NO SCROLL cursor, so they are sent as
    written.
    """
    if not plan.one_row:
        return (0, plan.rows) if plan.forward else None
    word = statement.word(1)
    if word in ('prior', 'last', 'backward'):
        return None
    if word in ('first', 'absolute', 'relative'):
        target = 1 if word == 'first' else _signed_count(statement, 2)
        if target is None or target <= 0:
            return None
        skip = target - 1 if word == 'relative' else target - position - 1
        return (skip, 1) if skip >= 0 else None
    # A count of 0 (FETCH 0, FORWARD 0): the current row again
    if statement.kind(1) == NUMBER or statement.punct(1) in ('+', '-'):
        return None
    if word == 'forward' and (statement.kind(2) == NUMBER or statement.punct(2) in ('+', '-')):
        return None
    return (0, 1)


def _close_result(result: Any) -> None:
    """Close a result (a server-side cursor's CLOSE, inside its transaction); never raises."""
    try:
        result.close()
    except Exception as exc:
        forget_frames(exc)
        _log.debug('database door: closing a result failed (%s)', type(exc).__name__)


# ==== The target's engine ======================================================


def _engine_url(target: Target) -> URL:
    """
    The target's URL with the driver the door uses: psycopg2 on PostgreSQL, pysqlite on SQLite.

    Args:
        target: The target.

    Returns:
        The URL.

    Raises:
        ValueError: The URL does not parse, or names another database than the target's dialect.
            The message never carries the URL.
    """
    # Step 1: parsed here, so a parse error (whose message quotes the URL) never leaves
    try:
        url = make_url(target.url)
    except Exception:
        raise ValueError('The database target URL could not be read.') from None
    # Step 2: the URL's database is the dialect's, and the driver is the door's
    backend = url.get_backend_name()
    if target.dialect == 'postgresql' and backend in ('postgresql', 'postgres'):
        return url.set(drivername='postgresql+psycopg2')
    if target.dialect == 'sqlite' and backend == 'sqlite':
        return url.set(drivername='sqlite+pysqlite')
    raise ValueError(f'The database target URL is not a {target.dialect} URL.')


def _sqlite_begin(conn: Connection) -> None:
    """Send BEGIN when SQLAlchemy begins a transaction, so a ``begin`` opens one in SQLite at once."""
    conn.exec_driver_sql('BEGIN')


# ==== Cursors ==================================================================

#: The execution options of a PostgreSQL statement read through a server-side cursor: psycopg2's named cursor,
#: a ``DECLARE ... CURSOR WITHOUT HOLD`` inside the statement's transaction. Never WITH HOLD: under PgBouncer's
#: transaction pooling nothing of a session outlives its transaction.
_PG_CURSOR_OPTIONS: Dict[str, Any] = {'stream_results': True}

#: The execution option of a statement sent with no values: the driver gets the text alone, so psycopg2 never
#: reads its ``%`` (text with no placeholder is sent exactly as written).
_NO_PARAMETERS: Dict[str, Any] = {'no_parameters': True}


@dataclass
class _Cursor:
    """
    One open cursor of a handle: its own connection, its read-only transaction, its result.

    Attributes:
        id: The id ``cursor_open`` answered (128 random bits).
        conn: The cursor's own connection, never the handle's PipeConnection.
        result: The statement's result, read with ``fetchmany``.
        columns: The result's columns.
        row_mode: ``'object'`` or ``'array'``.
        timeout: The statement timeout every fetch runs under, in seconds.
        opened: When it opened (``_clock``), for :data:`MAX_CURSOR_SECONDS`.
        pending: Rows read from the database and shaped, not yet returned, with their sizes and what each holds in
            the byte pool: a page cut by bytes leaves its next rows here, so nothing is lost.
        held: What the pending rows hold in the byte pool, counted at the cursor's gate between fetches.
    """

    id: str
    conn: Connection
    result: Any
    columns: List[str]
    row_mode: str
    timeout: float
    opened: float
    pending: Deque[Tuple[Any, int, int]] = field(default_factory=deque)
    held: int = 0


def _discard(conn: Connection) -> None:
    """Close a cursor's connection, rolling back its transaction; one that cannot close is invalidated. Never raises."""
    try:
        conn.close()
    except Exception as exc:
        forget_frames(exc)
        _log.debug('database door: closing a cursor connection failed (%s)', type(exc).__name__)
        try:
            conn.invalidate()
        except Exception as caught:
            forget_frames(caught)
            pass


# ==== Cancelling ================================================


def _op_clock() -> float:
    """The clock an operation's PostgreSQL deadline is read on (monotonic seconds; a test's to move)."""
    return time.monotonic()


def _dbapi_of(conn: Any) -> Any:
    """The DB-API connection under a SQLAlchemy connection (None for one with none: a stand-in's own may have one)."""
    return getattr(getattr(conn, 'connection', None), 'dbapi_connection', None)


def _dbapi_closed(dbapi: Any) -> bool:
    """Whether a DB-API connection the engine opened is closed (psycopg2's ``closed``; sqlite3 refuses any use)."""
    closed = getattr(dbapi, 'closed', None)
    if closed is not None:
        return bool(closed)
    try:
        dbapi.total_changes
    except Exception as caught:
        forget_frames(caught)
        return True
    return False


def _driver_cancel(dbapi: Any) -> None:
    """
    psycopg2's own cancel of whatever runs on a connection; never raises.

    ``cancel()`` asks the server, on a connection of its own, to cancel the
    running statement: thread-safe, and nothing if none runs.
    """
    try:
        dbapi.cancel()
    except Exception as exc:
        forget_frames(exc)
        _log.debug('database door: the driver cancel failed (%s)', type(exc).__name__)


def _sever(dbapi: Any) -> None:
    """
    Close a PostgreSQL connection's socket under the call blocked on it; never raises.

    psycopg2 holds the connection's own lock while a statement runs, so its
    ``close()`` would wait for the statement; shutting the socket down (on a
    duplicate of its descriptor, which leaves libpq's own to libpq) makes the
    blocked read return at once, and the statement fail as a lost connection.
    """
    try:
        sock = socket.fromfd(dbapi.fileno(), socket.AF_INET, socket.SOCK_STREAM)
    except Exception as exc:
        forget_frames(exc)
        _log.debug('database door: no socket to close under the operation (%s)', type(exc).__name__)
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except Exception as exc:
        forget_frames(exc)
        _log.debug('database door: closing the socket under the operation failed (%s)', type(exc).__name__)
    finally:
        sock.close()


def _page_rows_arg(args: Dict[str, Any]) -> int:
    """A fetch's ``maxRows``: a positive whole number, held to :data:`MAX_ROWS`; the cap when absent."""
    max_rows = args.get('maxRows')
    if max_rows is None:
        return MAX_ROWS
    if isinstance(max_rows, bool) or not isinstance(max_rows, int) or max_rows < 1:
        raise ValueError('"maxRows" must be a positive whole number')
    return min(max_rows, MAX_ROWS)


def _cursor_id_arg(args: Dict[str, Any]) -> str:
    """``cursorId``: the id ``cursor_open`` answered."""
    cursor_id = args.get('cursorId')
    if not isinstance(cursor_id, str) or not cursor_id:
        raise ValueError('"cursorId" must be the id cursor_open answered')
    return cursor_id


# ==== The backend ==============================================================


class DatabaseBackend:
    """
    One ``self.database`` handle's connection to its target (:class:`~ai.egress.doors.backend.Backend`).

    Built on the listener's worker pool; nothing connects until the first
    operation. Called one operation at a time; ``close`` ends it.

    Attributes:
        dialect: ``postgresql`` or ``sqlite``, answered to ``gw.open``.
    """

    def __init__(self, target: Target) -> None:
        """
        Build the target's engine (no pool) and the handle's R10 connection.

        Args:
            target: The target the handle reaches.

        Raises:
            ValueError: The target's dialect is not one the door speaks, or its URL is not of that dialect.
        """
        # Step 1: the dialect the node writes its SQL for
        if target.dialect not in DIALECTS:
            raise ValueError(f'The database door does not speak the {target.dialect} dialect.')
        self.dialect = target.dialect
        self._key = target.key
        # The open-transaction slots count by the binding, not the target
        self._slot_key = target.slot_key
        # A probe's SQLite file is opened only if it is there, and its journal mode is left as it is
        self._probe = target.probe and self.dialect == 'sqlite'
        # PostgreSQL: every connection goes through a gate of its own, which logs in with the target's DSN; its
        # reservations in the doors' byte pool count under the target's org, the person the binding acts for and
        # the pipeline's owner, each capped; one the target names none of is the gate's own
        self._dsn = target.url
        self._party = target.org_id
        self._person = target.person
        self._owner = target.owner
        # Step 2: an engine that pools nothing (R10: one connection per handle), with the values kept out of
        # SQLAlchemy's own error text; the connect arguments are the driver's
        url = _engine_url(target)
        if self.dialect == 'postgresql':
            # client_encoding is a connect parameter, which PgBouncer tracks per client: never a session SET.
            # standard_conforming_strings is read at the connect and refused when off (_require_conforming_strings),
            # never set by a startup option a pooler may refuse
            connect_args: Dict[str, Any] = {
                'connect_timeout': _CONNECT_TIMEOUT,
                'client_encoding': 'UTF8',
            }
            if CONFORMING_STARTUP_OPTION:
                connect_args['options'] = _PG_CONFORMING_OPTION
        else:
            # The listener's workers take turns on one handle, so the connection crosses threads
            connect_args = {'check_same_thread': False}
        try:
            self._engine: Engine = create_engine(
                url, poolclass=NullPool, hide_parameters=True, connect_args=connect_args
            )
        except Exception:
            raise ValueError(f'The database door could not build a {self.dialect} engine for its target.') from None
        # Step 3: every connect, the handle's and each cursor's, fails in a fixed sentence, and every
        # connection opened is known to cancel
        event.listen(self._engine, 'do_connect', self._on_do_connect)
        event.listen(self._engine, 'connect', self._on_connect_known)
        self._init_operation_state()
        # Step 4: SQLite's pragmas, guard and deadline on each connection, its transactions SQLAlchemy's (BEGIN at
        # begin)
        if self.dialect == 'sqlite':
            event.listen(self._engine, 'connect', self._on_sqlite_connect)
            event.listen(self._engine, 'begin', _sqlite_begin)
        else:
            # PostgreSQL: a connection reading backslashes as escapes is never used (a quoting mismatch), each node
            # statement's cursor reads raw text, every statement is armed at its gate and its flag kept,
            # and a connection's gate closes with it
            event.listen(self._engine, 'connect', self._on_pg_connect)
            event.listen(self._engine, 'checkout', self._on_pg_checkout)
            event.listen(self._engine, 'before_cursor_execute', self._on_pg_cursor)
            event.listen(self._engine, 'after_cursor_execute', self._on_pg_executed)
            event.listen(self._engine, 'close', self._on_pg_close)
            event.listen(self._engine, 'close_detached', self._on_pg_close_detached)
        self._pc = PipeConnection(self._engine)
        # The deadline SQLite's progress handler enforces, and whether it stopped the operation's statement
        self._deadline: Optional[float] = None
        self._interrupted = False
        # Whether this handle holds one of the target's transaction slots, and whether DDL ran in its transaction
        self._holds_slot = False
        self._ddl_in_transaction = False
        # SQLite: a timeout aborted the open transaction; everything but a rollback is refused until one
        self._aborted = False
        self._closed = False
        # The operation's timeout and its ceiling, which a cancelled statement's words name
        self._timeout = (0.0, 0.0)
        # The handle's open cursors by id, and why the last few that ended did, oldest first
        self._cursors: Dict[str, _Cursor] = {}
        self._gone: Dict[str, DoorQueryFailure] = {}
        # Cursors whose last fetch never reached the node, by id, each with why: the listener names them from
        # its loop (forfeit), and each closes as the handle's next operation starts, before it reads a row
        self._forfeits: Dict[str, DoorQueryFailure] = {}
        self._forfeit_lock = threading.Lock()
        # The cursors a node DECLAREd on execute, by name: whether the door guarded each and whether it is held
        self._node_cursors: Dict[str, _NodeCursor] = {}
        # Each connection's work_mem, read once (SHOW work_mem), by the connection's identity: each FETCH's bound
        self._work_mems: Dict[int, int] = {}
        # Each connection's server_version_num, read at its connect (no round trip), by the same identity: whether its
        # transactions set the client check (CLIENT_CHECK_INTERVAL, PostgreSQL 14+)
        self._server_versions: Dict[int, int] = {}

    # ---- The Backend protocol ------------------------------------------------

    @property
    def in_transaction(self) -> bool:
        """Whether a transaction ``begin`` opened is open on the handle."""
        return self._pc.in_transaction

    def call(self, op: str, args: Dict[str, Any], data: Optional[bytes]) -> Tuple[Dict[str, Any], Optional[bytes]]:
        """
        Run one operation of the database door.

        Args:
            op: ``execute``, ``read``, ``explain``, ``schema``, ``begin``,
                ``commit``, ``rollback``, ``cursor_open``, ``cursor_fetch`` or
                ``cursor_close``.
            args: The wire's arguments (interface §2): ``sql``, ``params``,
                ``rowMode``, ``maxRows``, ``timeout``, ``generated``,
                ``tables``, ``refresh``, ``cursorId``.
            data: Not used: the database door has no binary payload.

        Returns:
            The reply body, and no payload.

        Raises:
            DoorRefusal: The handle is closed, or the handle's cursors are at their cap.
            DoorQueryFailure: The database's failure, or the operation's own bound, by kind; ``busy`` for a
                begin past the binding's open transactions; ``timeout`` for an operation :meth:`cancel` stopped.
            ValueError: Arguments not of the operation's shape.
        """
        # Step 1: the handle and the operation; a closed handle's cursors are gone with it
        if args is None:
            args = {}
        if not isinstance(args, dict):
            raise ValueError('The arguments must be an object')
        if self._closed:
            if op == 'cursor_close':
                return {}, None
            if op == 'cursor_fetch':
                raise self._gone_failure(args.get('cursorId'), _CURSOR_HANDLE_CLOSED)
            raise DoorRefusal(_CLOSED)
        handler = self._OPS.get(op)
        if handler is None:
            raise ValueError(f'"{op}" is not an operation of the database door')
        # Step 2: cursors past their life bound close first, whatever the operation, so their connections go. Any
        # operation but execute (which looks at its statement first) may run a node statement on the handle's
        # connection that puts another query under a node cursor's name: none stays verified
        self._reap_cursors()
        # A cursor whose last page never reached the node closes before anything reads it on
        self._apply_forfeits()
        if op != 'execute':
            self._unverify()
        # Step 3: run it, as the one operation cancel() may interrupt; a failure leaves by its kind, with no
        # statement in it and no chained cause (a cancelled one as a timeout)
        self._timeout = (0.0, 0.0)
        self._kept = 0
        self._page_held = 0
        self._kept_extra = 0
        self._row_held = 0
        self._pending_held = 0
        self._reply_dbapi = None
        self._reply_charge = None
        self._op_flag = None
        self._memory_limit = LIMIT_POOL
        self._arm_spec = None
        self._op_reads = op in _READ_OPS
        self._pooler_full = False
        with self._cancel_lock:
            self._op_seq += 1
            self._running = True
            # A cancel that came after the listener handed the operation over and before it started here is not
            # lost: the operation starts cancelled (every statement it sends bounded to 1 ms, the grace and the
            # sever armed at once)
            pending = self._cancel_pending
            self._cancel_pending = False
            self._cancelled = pending
            self._interrupted = pending
            # A kept cancel (a close, a binding's end) is never the operation's own deadline
            self._cancel_closed = pending
            self._commit_sent = False
            self._finished.clear()
            seq = self._op_seq
        # One budget of pool waits for the whole operation, every statement and FETCH of it (memory rule 3)
        self._begin_gates()
        if pending:
            threading.Thread(target=self._cut, args=(seq,), name='rr-doors-cancel', daemon=True).start()
        try:
            body = handler(self, args)
            try:
                # A statement the gate cut that no reader of the door's looked at (a catalog query of a
                # reflection) fails the operation; it is never answered as if its rows were whole
                self._refuse_unseen_flag()
                # The reply's bytes stay counted until its frame is written, not to the operation's end
                # Never handed over with less counted than it keeps (refused in memory words instead)
                refusal = 'cursor' if op == 'cursor_fetch' else 'reply' if op in _READ_OPS else 'reply_ran'
                self._hand_reply(self._reply_dbapi, self._kept + self._kept_extra + self._row_held, refusal=refusal)
                charge, self._reply_charge = self._reply_charge, None
                return (Reply.of(body, charge) if charge is not None else body), None
            except BaseException:
                # A cursor's fetch moved the cursor past the page it built; a failure before that page is
                # handed over closes the cursor, so its next fetch is told why and never answered the rows after it
                self._lose_page(op, args, _WHY_REPLY_FAILED)
                raise
        except DoorRefusal:
            raise
        except DoorQueryFailure as raised:
            # A close's cancel says so; the operation's own timeout after a pool wait is a memory refusal
            closed = getattr(self, '_cancel_closed', False)
            told = _cancelled_words(raised, closed) if closed else self._waited(raised)
            if told is raised:
                raise
            raise told from None
        except Exception as exc:
            failure = _door_failure(exc, timed_out=self._interrupted, timeout=self._timeout)
            if failure is None:
                raise
            if failure.kind == KIND_LOST and self._pooler_was_full():
                failure = DoorQueryFailure(KIND_BUSY, _POOLER_FULL.format(limit=MAX_OPEN_TRANSACTIONS))
            closed = getattr(self, '_cancel_closed', False)
            failure = _cancelled_words(failure, closed) if closed else self._waited(failure)
            _log.debug('database door: %s failed as %s (%s)', op, failure.kind, type(exc).__name__)
            raise failure from None
        finally:
            # Step 4: a transaction that ended, however it ended, gives its slot back; every gate gives back what
            # the operation reserved in the byte pool but an open cursor's pending rows; a reply that was
            # never answered gives its bytes back; the gates of connections that closed during it close now (their
            # rows were handed over); then cancel() has nothing to do
            try:
                self._settle()
            finally:
                unanswered, self._reply_charge = self._reply_charge, None
                if unanswered is not None:
                    unanswered.release()
                self._release_gates()
                with self._cancel_lock:
                    self._running = False
                    closed, self._closed_gates = list(self._closed_gates.values()), {}
                    self._finished.set()
                self._close_gates(closed)

    def cancel(self) -> None:
        """
        Interrupt the running operation from another thread (``Backend.cancel``); never raises.

        Nothing runs: the cancel is kept, and the next operation
        starts cancelled: the listener cancels an operation it has handed to
        a worker that has not started it yet (a close, a binding's end), and
        that cancel is not lost. Otherwise, once per operation: on
        PostgreSQL, each connection's gate sends the database a cancel of
        its own (:meth:`~.pg_gate.Gate.cancel`: on an idle connection it does
        nothing); on SQLite, the progress handler stops the running
        statement at its next few thousand steps (inside the operation's
        deadline block only, so a unit's rollback is never cut short), and
        nothing here touches the SQLite connection while a statement runs on
        it (a call into it from this thread deadlocked
        against the progress handler). If the operation has not returned
        within :data:`CANCEL_GRACE_SECONDS`, each PostgreSQL connection's
        socket is closed under it (:func:`_sever`) and its gate closed, both
        sides, so the blocked call returns, failing as a lost connection:
        those connections are unusable, and the gateway closes the backend.
        The operation's failure is answered as a timeout.
        """
        self._cancel(keep=True)

    def running_seq(self) -> Optional[int]:
        """
        The running operation's sequence number, None when none runs: what a later cancel of it names.

        The watchdog reads it when it fires, on the listener's loop, and its
        cancel (:meth:`cancel_running`), on a thread of its own, cuts that
        operation only.
        """
        with self._cancel_lock:
            return self._op_seq if self._running else None

    def cancel_running(self, seq: Optional[int] = None) -> None:
        """
        Interrupt the operation running now, and nothing later: the watchdog's cancel.

        The watchdog is armed only once its operation runs, but is disarmed
        on the listener's loop after the worker returns, so it can fire in
        between. Then nothing runs, and this, unlike :meth:`cancel`, keeps
        nothing for the handle's next operation, which a late watchdog must
        never cut. Its cancel runs on a thread of its own, which can start
        after its operation ended and the next one began: given ``seq``
        (:meth:`running_seq` when it fired), it cuts that operation only.
        Never raises.

        Args:
            seq: The operation to cut; None for whichever runs now.
        """
        self._cancel(keep=False, seq=seq)

    def forfeit(self, op: str, args: Any, why: str) -> None:
        """
        A reply that never reached the node: the cursor its fetch moved is closed, and its next fetch told why.

        The listener calls it from its loop when it cannot hand over a reply
        this backend returned: the frame was not written (the node's
        connection closed, the frame could not be built), the operation was
        answered as timed out, or the rows the listener kept for ``gw.page``
        were dropped unread. The database already moved the cursor past those
        rows and a cursor cannot go back, so it is never read on past them.
        Only ``cursor_fetch`` moves anything a later operation follows; any
        other operation is ignored. Nothing closes here (no I/O on the
        listener's loop, and another operation may be running): the cursor
        closes as the handle's next operation starts, before any row is read
        (:meth:`_apply_forfeits`). A cursor this backend never had (the
        listener reopened the handle) is remembered gone in the same words.
        Thread-safe; never raises.

        Args:
            op: The operation whose reply was lost.
            args: Its arguments (``cursorId``).
            why: What stopped its rows, a clause in the listener's words.
        """
        cursor_id = args.get('cursorId') if op == 'cursor_fetch' and isinstance(args, dict) else None
        if not isinstance(cursor_id, str) or not cursor_id:
            return
        failure = DoorQueryFailure(KIND_CURSOR_GONE, _CURSOR_REPLY_LOST.format(why=why))
        with self._forfeit_lock:
            self._forfeits.pop(cursor_id, None)
            self._forfeits[cursor_id] = failure
            while len(self._forfeits) > _GONE_KEPT:
                del self._forfeits[next(iter(self._forfeits))]

    def _cancel(self, *, keep: bool, seq: Optional[int] = None) -> None:
        """
        :meth:`cancel`'s and :meth:`cancel_running`'s body: ``keep`` holds a cancel that finds nothing running.

        Args:
            keep: True to keep it for the next operation (a close, a binding's
                end); False to drop it (the watchdog's, which only a running
                operation can earn).
            seq: The operation to cut, None for whichever runs: another running answers nothing.
        """
        try:
            # Step 1: the running operation, once; a close's cancel kept first, so one that comes before the start
            # is not lost; one named for an operation that ended cuts nothing
            with self._cancel_lock:
                if not self._running:
                    self._cancel_pending = self._cancel_pending or keep
                    return
                if seq is not None and seq != self._op_seq:
                    return
                self._cancel_pending = False
                if self._cancelled:
                    return
                self._cancelled = True
                self._interrupted = True
                # A kept cancel is a close's or a binding's end, the watchdog's is the deadline: told apart
                self._cancel_closed = keep
                seq = self._op_seq
            # Step 2: the database's cancel, then the grace and the sever
            self._cut(seq)
        except Exception as exc:
            forget_frames(exc)
            _log.debug('database door: cancel failed (%s)', type(exc).__name__)

    def _cut(self, seq: int) -> None:
        """
        Cancel operation ``seq``'s statements on PostgreSQL, then, past the grace, close its sockets under it.

        SQLite: nothing (its progress handler stops the statement, and no call
        goes into a connection a statement runs on). Never raises.
        """
        try:
            if self.dialect != 'postgresql':
                return
            # Step 1: the connections as they are now (psycopg2's closed is a flag read: nothing waits on it)
            with self._cancel_lock:
                live = list(self._live)
                gates = dict(self._gates)
            live = [dbapi for dbapi in live if not _dbapi_closed(dbapi)]
            # Step 2: the gate's cancel (it returns at once); psycopg2's own only for a connection with no gate
            for dbapi in live:
                gate = gates.get(id(dbapi))
                if gate is not None:
                    gate.cancel()
                else:
                    threading.Thread(target=_driver_cancel, args=(dbapi,), name='rr-doors-cancel', daemon=True).start()
            # Step 3: still running after the grace: its sockets are closed under it, and its gates, both sides
            if self._finished.wait(CANCEL_GRACE_SECONDS):
                return
            with self._cancel_lock:
                if not self._running or self._op_seq != seq:
                    return
            for dbapi in live:
                _sever(dbapi)
                gate = gates.get(id(dbapi))
                if gate is not None:
                    gate.close()
        except Exception as exc:
            forget_frames(exc)
            _log.debug('database door: cancel failed (%s)', type(exc).__name__)

    def close(self) -> None:
        """Close every cursor, roll back an open transaction, close the connection and dispose of the engine; idempotent, never raises."""
        if self._closed:
            return
        self._closed = True
        self._aborted = False
        with self._cancel_lock:
            self._cancel_pending = False
        # Each cursor's connection closes, rolling back its read
        for cursor in list(self._cursors.values()):
            self._close_cursor(cursor, _CURSOR_HANDLE_CLOSED)
        # PipeConnection.close rolls back an open transaction as the connection closes, and never raises
        try:
            self._pc.close()
        except Exception as exc:
            forget_frames(exc)
            _log.debug('database door: closing the connection failed (%s)', type(exc).__name__)
        self._settle()
        try:
            self._engine.dispose()
        except Exception as exc:
            forget_frames(exc)
            _log.debug('database door: disposing of the engine failed (%s)', type(exc).__name__)
        # Every gate still open closes with its connection (each closes itself once libpq's side is gone, too)
        with self._cancel_lock:
            gates, self._gates = list(self._gates.values()), {}
        for gate in gates:
            try:
                gate.close()
            except Exception as exc:
                forget_frames(exc)
                _log.debug('database door: closing a gate failed (%s)', type(exc).__name__)

    # ---- Operations ---------------------------------------------------------

    def _execute(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Run one statement: in the open transaction, or as a unit of its own.

        The text is one statement the door's rules take (:mod:`.statements`),
        checked before anything is sent. A ``CREATE``, ``ALTER`` or ``DROP``
        drops the target's cached schema before it runs and after it ends;
        inside a transaction, again when the transaction ends.
        """
        # Step 1: the arguments, all checked before anything is sent
        statement = parse_statement(_sql_arg(args), self.dialect)
        # A node cursor stays verified only through its own FETCHes and MOVEs
        fetched = statement.first_keyword in ('fetch', 'move') and len(statement) > 1
        self._unverify(statement.name(len(statement) - 1) if fetched else None)

        # Step 1b: a bare BEGIN, COMMIT or ROLLBACK (or START TRANSACTION, END, ABORT) is the door's own begin,
        # commit or rollback, as R10 maps a savepoint statement onto its own: the SQL a node or a person sent on its
        # own connection keeps working, and the door's bounds and its transaction record stay the door's. The
        # reply carries inTransaction, which the node's door reads as it does begin's
        verb = transaction_verb(statement)
        if verb is not None:
            body = {'begin': self._begin, 'commit': self._commit, 'rollback': self._rollback}[verb]({})
            return {'columns': [], 'rows': [], 'affectedRows': 0, **body}
        # Step 1c: the transaction's modes in the node's own words: BEGIN or START TRANSACTION with
        # modes is begin with them; SET TRANSACTION sets them as the transaction's first statement
        opened = begin_modes(statement)
        if opened is not None:
            modes = {'isolation': opened.isolation, 'readOnly': opened.read_only, 'deferrable': opened.deferrable}
            return {'columns': [], 'rows': [], 'affectedRows': 0, **self._begin(modes)}
        modes = set_transaction_modes(statement)
        if modes is not None:
            return self._set_transaction(modes)

        params = self._params_arg(args)
        row_mode = _row_mode_arg(args)
        max_rows = _max_rows_arg(args, DEFAULT_EXECUTE_ROWS)
        # A write (every execute but a bare transaction verb, backend.WRITE_DEADLINE): the node's own timeout, held
        # to the door's ceiling only while WRITE_DEADLINE names one (it names none)
        timeout = _timeout_arg(args, DEFAULT_EXECUTE_TIMEOUT, WRITE_DEADLINE)
        self._timeout = (timeout, WRITE_DEADLINE)
        ddl = statement.first_keyword in _DDL_WORDS
        try:
            # Step 2: under the handle's lock, the transaction decides what the rules take and the path
            with self._pc.held():
                in_transaction = self._pc.in_transaction
                refuse_statement(statement, read_path=False, in_transaction=in_transaction)
                if ddl:
                    _schema_drop(self._key)
                if in_transaction:
                    self._ddl_in_transaction = self._ddl_in_transaction or ddl
                    # From the node's first statement on, PostgreSQL takes no isolation level for the transaction
                    self._tx_fresh = False
                    return self._execute_joined(statement, params, row_mode, max_rows, timeout)
                return self._execute_unit(statement, params, row_mode, max_rows, timeout)
        finally:
            # Step 3: committed DDL retires a reflection another handle ran meanwhile
            if ddl and not self._pc.in_transaction:
                _schema_drop(self._key)

    def _execute_unit(
        self, statement: Statement, params: Optional[List[Any]], row_mode: str, max_rows: int, timeout: float
    ) -> Dict[str, Any]:
        """
        A statement as a unit of its own: committed on success, rolled back on a failure, an overflow or a timeout.

        DML ... RETURNING on a relation whose rules PostgreSQL will not run
        inside WITH (:data:`_PG_RULES_IN_WITH`) is run again, unwrapped, in a
        fresh unit: the wrapper's unit rolled back with nothing done.
        """
        try:
            return self._unit_once(statement, params, row_mode, max_rows, timeout, wrap=True)
        except _WrapRefused as caught:
            forget_frames(caught)
            return self._unit_once(statement, params, row_mode, max_rows, timeout, wrap=False)

    def _unit_once(
        self,
        statement: Statement,
        params: Optional[List[Any]],
        row_mode: str,
        max_rows: int,
        timeout: float,
        *,
        wrap: bool,
    ) -> Dict[str, Any]:
        """One unit of :meth:`_execute_unit`; ``wrap`` False sends DML ... RETURNING as written."""
        # The deadline ends before the unit's commit or rollback, which must never be interrupted
        with self._pc.unit() as conn, self._time_limit(timeout):
            # The overflow is raised inside the unit, so a write that overflowed (INSERT ... RETURNING) rolls back
            self._set_pg_bounds(conn, timeout)
            result = self._run(
                conn,
                statement,
                params,
                max_rows=max_rows,
                rules=_RULES_UNIT if wrap else _RULES_UNWRAPPED,
                read_path=False,
                in_transaction=False,
            )
            body = self._collect(result, row_mode, max_rows, conn)
            # A statement the gate cut that no reader looked at fails the unit before its commit
            self._refuse_unseen_flag()
            # A statement that can leave a session object past the commit (a held cursor, a temporary table, a
            # prepared statement, a LISTEN) has it cleared first, so nothing of it sits on the pooled server
            # connection; its unit pays this one round trip, every other unit none
            if self.dialect == 'postgresql' and _leaves_session_objects(statement):
                conn.exec_driver_sql(SESSION_CLEAR)
            # The unit's commit goes out as the block ends: from here a memory failure never says rolled back
            self._commit_sent = True
            return body

    def _execute_joined(
        self, statement: Statement, params: Optional[List[Any]], row_mode: str, max_rows: int, timeout: float
    ) -> Dict[str, Any]:
        """
        A statement in the open transaction; a savepoint statement through ``PipeConnection.execute``.

        As R10 does, a failure leaves the transaction open for the caller, and
        an overflow fails the statement while what it wrote stays in the
        transaction until the caller rolls it back. A timeout aborts the
        transaction, on both dialects: PostgreSQL's own aborted
        state, and on SQLite the handle's record of it (the interrupt may
        have rolled the transaction back), so the next statement can never
        run, and commit, outside it.
        """
        savepoint = _SAVEPOINT_STMT.match(statement.text) is not None
        # Step 1: a transaction aborted takes nothing but its rollback (PostgreSQL: or the ROLLBACK TO that recovers
        # it, which needs no bounds); a usable one gets the door's bounds before the statement
        with self._pc.connection() as conn:
            self._refuse_if_aborted()
            if self.dialect == 'postgresql':
                if not _transaction_aborted(conn):
                    conn.exec_driver_sql(_pg_bounds(timeout, self._checks_client(conn), self._pg_version(conn)))
                elif not savepoint:
                    raise TransactionAbortedError(_PG_TRANSACTION_ABORTED)
            dbapi = conn.connection.dbapi_connection
        try:
            with self._time_limit(timeout):
                # Step 2: a savepoint statement maps onto R10's managed savepoints
                if savepoint:
                    self._pc.execute(statement.text, params, row_mode, max_rows)
                    return {'columns': [], 'rows': [], 'affectedRows': 0}
                # Step 3: any other statement marks the transaction before it is sent, as PipeConnection.execute
                # does (R10's mark that work of it may be in the database), and its rows are read as they come
                with self._pc.connection() as conn:
                    self._pc._may_be_durable = True
                    result = self._run(
                        conn,
                        statement,
                        params,
                        max_rows=max_rows,
                        rules=_RULES_SAVEPOINT,
                        read_path=False,
                        in_transaction=True,
                    )
                    return self._collect(result, row_mode, max_rows, conn)
        except DoorQueryFailure:
            raise
        except Exception as exc:
            # Step 4: a timeout aborts the transaction on both dialects; SQLite records it, PostgreSQL holds it
            timed_out = self._interrupted or _pg_code(exc) == _PG_QUERY_CANCELED
            if timed_out:
                if self.dialect == 'sqlite':
                    self._aborted = True
                raise DoorQueryFailure(KIND_ABORTED, _aborted_by_timeout(timeout, self._timeout[1])) from None
            # SQLite may end the whole transaction under another failed statement (a full disk): the handle
            # forgets it rather than run the caller's next statements outside any transaction
            if self.dialect == 'sqlite' and self._pc.in_transaction and not getattr(dbapi, 'in_transaction', True):
                self._pc.close()
                raise DoorQueryFailure(KIND_LOST, _SQLITE_FAILURE_ENDED_TRANSACTION) from None
            raise

    def _read(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Run one statement read-only and time-limited, its work always rolled back.

        Inside an open transaction it runs in a savepoint and sees the
        transaction's writes; ``generated=True`` is refused there.
        """
        # Step 1: the arguments, all checked before anything is sent
        statement = parse_statement(_sql_arg(args), self.dialect)
        refuse_statement(statement, read_path=True, in_transaction=False)
        params = self._params_arg(args)
        row_mode = _row_mode_arg(args)
        max_rows = _max_rows_arg(args, DEFAULT_READ_ROWS)
        timeout = _timeout_arg(args, DEFAULT_READ_TIMEOUT, MAX_TIMEOUT)
        self._timeout = (timeout, MAX_TIMEOUT)
        generated = _flag_arg(args, 'generated')
        # Step 2: the read, on the connection its scope gives
        with self._read_scope(generated, timeout) as conn:
            result = self._run(conn, statement, params, max_rows=max_rows, read_path=True, in_transaction=False)
            return self._collect(result, row_mode, max_rows, conn)

    def _explain(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Ask the database to plan a statement: ``{valid, error}``.

        It runs as ``read`` does, so a plan that fails inside the caller's
        transaction rolls back only its own savepoint and the earlier writes
        stay. A failure is the answer, never an error; R10's refusals (a
        generated statement in a transaction, an aborted transaction) are,
        and so is a connect failure (its fixed sentence, never the
        driver's text inside a success).
        """
        # Step 1: the arguments; the plan's time limit is the door's own
        statement = parse_statement(_sql_arg(args), self.dialect)
        refuse_statement(statement, read_path=True, in_transaction=False)
        generated = _flag_arg(args, 'generated')
        self._timeout = (EXPLAIN_TIMEOUT, EXPLAIN_TIMEOUT)
        # Step 2: the plan; the database's refusal is the answer
        # The plan's text: EXPLAIN and the statement as written, with no values (a $n is the database's to judge)
        plan = f'EXPLAIN {statement.text}'
        try:
            with self._read_scope(generated, EXPLAIN_TIMEOUT) as conn:
                self._check_wire(conn, plan, None, 'explain', read_path=True, in_transaction=False)
                conn.exec_driver_sql(plan, None, execution_options=_NO_PARAMETERS).close()
        except Exception as exc:
            if not _is_db_failure(exc):
                raise
            # A database failure always names itself: a timeout, or the driver's message without the statement
            return {
                'valid': False,
                'error': str(_door_failure(exc, timed_out=self._interrupted, timeout=self._timeout)),
            }
        return {'valid': True, 'error': None}

    def _schema(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Return the target's tables, their columns, primary keys and foreign keys, from the cache while it is fresh.

        The reply::

            {
                'tables': {table: [{'name': str, 'type': str, 'nullable': bool}]},
                'primary_key': {table: [column, ...]},
                'foreign_keys': {table: [{'columns': [column], 'referred_table': str, 'referred_columns': [column]}]},
            }

        ``tables`` keeps the interface's shape (§1.4); ``primary_key`` and
        ``foreign_keys`` are ``_getDatabaseSchema``'s own keys and shapes, per
        table, which ``rocketride_sql``'s ``get_schema`` and its NL-to-SQL
        prompt show. Every table in the reply is a key of all three maps (an
        empty list when it has no key). ``tables=[...]`` names the tables
        wanted; a name the database lacks is left out.

        Inside an open transaction the schema is reflected in a savepoint, so
        the handle sees its own uncommitted DDL, and is neither read from nor
        stored in the cache, which every handle of the target shares.

        A reflection stops at :data:`SCHEMA_TOTAL_SECONDS` as a whole (each
        catalog query also at :data:`SCHEMA_TIMEOUT`) and at
        :data:`MAX_RESULT_BYTES`, each refusal naming its bound.
        """
        # Step 1: the arguments; the reflection's time limits are the door's own
        names = _tables_arg(args)
        refresh = _flag_arg(args, 'refresh')
        whole = (SCHEMA_TIMEOUT, SCHEMA_TIMEOUT) if self.dialect == 'postgresql' else (SCHEMA_TOTAL_SECONDS,) * 2
        self._timeout = whole
        if refresh:
            _schema_drop(self._key)
        deadline = _monotonic() + SCHEMA_TOTAL_SECONDS
        with self._pc.held():
            # Step 2: inside a transaction, what the transaction sees
            if self._pc.in_transaction:
                self._refuse_if_aborted()
                self._tx_fresh = False
                with self._pc.discarded() as conn, self._time_limit(SCHEMA_TOTAL_SECONDS):
                    return _pick_tables(_reflect(conn, deadline, self._schema_limit(conn)), names)
            # Step 3: outside one, the cache, else a reflection stored unless DDL retired it meanwhile
            cached, generation = _schema_lookup(self._key)
            if cached is None:
                with self._pc.connection() as conn, self._time_limit(SCHEMA_TOTAL_SECONDS):
                    cached = _reflect(conn, deadline, self._schema_limit(conn, clear=True))
                # A catalog query the gate cut is never cached (looked at before the cache, not after it)
                self._refuse_unseen_flag()
                _schema_store(self._key, generation, cached)
            return _pick_tables(cached, names)

    def _schema_limit(self, conn: Connection, *, clear: bool = False) -> Callable[[float], None]:
        """
        What bounds a reflection's next catalog queries to the seconds left.

        PostgreSQL: ``SET LOCAL statement_timeout`` of :data:`SCHEMA_TIMEOUT`
        or the seconds left, whichever is less. SQLite: nothing (its progress
        handler holds the whole reflection to :data:`SCHEMA_TOTAL_SECONDS`).

        Args:
            conn: The connection the reflection runs on.
            clear: The reflection opens its own transaction (outside the
                node's): the first bound's message carries the session reset
                (:meth:`_session_reset`) and :data:`SESSION_CLEAR`,
                committed before the reflection's own READ COMMITTED
                transaction begins (:data:`_PG_RECOMMIT`), so
                no search_path or temporary table an earlier client of the
                pooled server connection left hides a table from it.

        Returns:
            The bound, called with the seconds left before each table's catalog queries.
        """
        pending = [clear and self.dialect == 'postgresql']

        def limit(left: float) -> None:
            if self.dialect == 'postgresql':
                bound = _pg_timeout_statement(min(SCHEMA_TIMEOUT, left))
                if pending[0]:
                    pending[0] = False
                    bound = (
                        f'{self._session_reset(conn)}; {SESSION_CLEAR}; {_PG_RECOMMIT}; {transaction_head()}; {bound}'
                    )
                conn.exec_driver_sql(bound)

        return limit

    def _begin(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Open the handle's transaction, within its binding's cap on open transactions (C13).

        Past the cap it answers ``busy`` (:func:`take_transaction_slot`):
        nothing was begun, retryable. On PostgreSQL the transaction's first
        statement pins how the node's text is read (:data:`_PG_PINNED`), as
        every transaction the door runs does, and the same message first resets
        the session's settings (:func:`_pg_session_reset`) and clears its
        objects (:data:`SESSION_CLEAR`), committed before the node's
        transaction begins (:meth:`_pg_opening`).

        The transaction's modes: ``isolation`` (``read
        committed``, ``repeatable read``, ``serializable``; ``read uncommitted``
        runs as read committed on PostgreSQL), ``readOnly`` and
        ``deferrable``, each optional. On PostgreSQL they are ``SET
        TRANSACTION`` at the head of the same opening message, before every
        statement that takes a snapshot (PostgreSQL refuses an isolation level
        after the first query): no round trip more. On SQLite every
        transaction is serializable already, so any isolation is taken (none
        is weaker than what runs); READ ONLY and DEFERRABLE are refused in
        words before anything is begun.

        Args:
            args: ``{isolation?, readOnly?, deferrable?}``.

        Returns:
            ``{inTransaction}``.

        Raises:
            ValueError: An argument of the wrong shape, or a mode SQLite has not.
        """
        modes = _modes_arg(args)
        self._refuse_modes(modes)
        with self._pc.held():
            # A second begin is PipeConnection's own refusal, and takes no slot
            if not self._pc.in_transaction:
                take_transaction_slot(self._slot_key)
                self._holds_slot = True
            self._pc.begin()
            self._tx_modes, self._tx_fresh = modes, True
            if self.dialect == 'postgresql':
                with self._pc.connection() as conn:
                    conn.exec_driver_sql(self._pg_opening(conn, modes))
            return {'inTransaction': self._pc.in_transaction}

    def _pg_opening(self, conn: Connection, modes: TransactionModes) -> str:
        """
        The message that opens the node's transaction on PostgreSQL, in its one round trip.

        In order: the session reset (:func:`_pg_session_reset`) and
        :data:`SESSION_CLEAR`, committed in the transaction psycopg2's BEGIN
        opened (:data:`_PG_RECOMMIT`), so a rollback never undoes them and
        ``UNLISTEN *`` has taken effect; then the node's transaction:
        ``SET TRANSACTION READ ONLY`` when READ ONLY is named, else read-write
        (:data:`_PG_READ_WRITE`, whatever the role's default); its isolation
        and DEFERRABLE (:func:`transaction_head`: the node's, else READ
        COMMITTED and NOT DEFERRABLE, whatever the session's defaults); the
        pins; the client check where the server takes it. Every statement of
        the node's transaction here is a SET, which takes no snapshot, so the
        modes are set before any query, as PostgreSQL requires; the node's
        first statement takes the snapshot, as after PostgreSQL's own BEGIN.

        Args:
            conn: The handle's connection.
            modes: The transaction's modes.

        Returns:
            The message.
        """
        # The reset and the clear, committed; then READ ONLY or read-write first, the isolation and DEFERRABLE
        # named or not
        parts = [self._session_reset(conn), SESSION_CLEAR, _PG_RECOMMIT]
        parts += ['SET TRANSACTION READ ONLY' if modes.read_only else _PG_READ_WRITE, transaction_head(modes)]
        parts.append(_pg_pins(self._pg_version(conn)))
        if self._checks_client(conn):
            parts.append(_pg_client_check_statement())
        return '; '.join(parts)

    def _refuse_modes(self, modes: TransactionModes) -> None:
        """
        Refuse, before anything is begun or sent, a mode the target's database has not.

        SQLite runs every transaction serializable, so an isolation level is
        taken (none asks for less than that); it has no READ ONLY or
        DEFERRABLE transaction.

        Raises:
            ValueError: READ ONLY or DEFERRABLE on SQLite, in words.
        """
        if self.dialect == 'sqlite' and (modes.read_only or modes.deferrable):
            raise ValueError(
                'This database is SQLite, whose transactions are serializable and have no READ ONLY or DEFERRABLE '
                'mode: begin without them (any isolation level is taken, and runs serializable).'
            )

    def _set_transaction(self, modes: TransactionModes) -> Dict[str, Any]:
        """
        A node's ``SET TRANSACTION <modes>``: its transaction's modes, as PostgreSQL takes them.

        - As the first statement of the transaction begin opened (nothing of
          the node's ran in it yet): the modes are the transaction's. The
          door's opening message already took the transaction's snapshot (its
          clear), after which PostgreSQL refuses an isolation level, so the
          empty transaction is rolled back and opened again with the modes in
          its opening message (the earlier modes kept unless named again): two
          round trips more, for this statement only. Nothing of the node's is
          lost: nothing of it had run.
        - Later in the transaction: READ ONLY alone is sent as written, as
          PostgreSQL takes it after a query (SQLite, which has none, refuses
          it as begin does); any other mode is refused in PostgreSQL's own
          words, before anything is sent, so the transaction stays as it was
          (PostgreSQL's refusal would abort it).
        - With no transaction open: refused in words (PostgreSQL only warns and
          sets nothing).

        Args:
            modes: The statement's modes.

        Returns:
            An execute's empty reply, with ``inTransaction``.

        Raises:
            ValueError: No transaction open, a mode after a query, or a mode SQLite has not.
        """
        with self._pc.held():
            # Step 1: a mode belongs to the transaction begin opened
            if not self._pc.in_transaction:
                raise StatementError(
                    'SET TRANSACTION sets the mode of the transaction begin opened, and none is open on this door: '
                    'name the modes in begin (isolation, readOnly, deferrable), or send BEGIN ISOLATION LEVEL ....'
                )
            self._refuse_if_aborted()
            # Step 2: after a query, PostgreSQL's rules, without aborting the transaction
            if not self._tx_fresh:
                if modes.isolation is not None:
                    raise StatementError('SET TRANSACTION ISOLATION LEVEL must be called before any query')
                if modes.deferrable is not None:
                    raise StatementError('SET TRANSACTION [NOT] DEFERRABLE must be called before any query')
                if modes.read_only is False:
                    raise StatementError('transaction read-write mode must be set before any query')
                # SQLite has no READ ONLY transaction: refused as begin refuses it, never recorded as set
                self._refuse_modes(modes)
                if self.dialect == 'postgresql':
                    with self._pc.connection() as conn:
                        conn.exec_driver_sql('SET TRANSACTION READ ONLY')
                self._tx_modes = self._tx_modes.merged(modes)
                return {'columns': [], 'rows': [], 'affectedRows': 0, 'inTransaction': True}
            # Step 3: the first statement: the transaction opened again with its modes (SQLite: taken as they are)
            merged = self._tx_modes.merged(modes)
            self._refuse_modes(merged)
            if self.dialect == 'postgresql':
                self._pc.finish(commit=False)
                self._pc.begin()
                with self._pc.connection() as conn:
                    conn.exec_driver_sql(self._pg_opening(conn, merged))
            self._tx_modes = merged
            return {'columns': [], 'rows': [], 'affectedRows': 0, 'inTransaction': self._pc.in_transaction}

    def _commit(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Commit the handle's transaction (an aborted one is rolled back and refused, R10)."""
        return self._finish(commit=True)

    def _rollback(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Roll back the handle's transaction."""
        return self._finish(commit=False)

    def _finish(self, *, commit: bool) -> Dict[str, Any]:
        """
        End the handle's transaction through ``PipeConnection.finish``, telling apart R10's two "no transaction" outcomes.

        - Nothing of the handle's last transaction can be in the database:
          R10 raises ``NoTransactionOpenError``, which leaves as
          ``no_transaction`` (by class, in :func:`_door_failure`).
        - Work of the last one may be in the database (it was written,
          committed, or its commit went unanswered): R10 raises a plain
          ``ValueError`` with no class of its own. It is the only plain
          ``ValueError`` ``finish`` raises, so that condition (exactly
          ``ValueError``, not a subclass, with no transaction open) is mapped
          here, to ``no_transaction_work``, never ``no_transaction``.

        A commit of an aborted transaction is rolled back and answers
        ``aborted_commit`` on both dialects: the door refuses
        every statement that commits by itself (:mod:`.statements`), so
        nothing of it is in the database, whatever was written in it. On
        SQLite the handle's record of the abort says so; a rollback clears it
        (and on PostgreSQL after a statement the gate could not read for want
        of memory, which the door counts as aborting it).

        A COMMIT's bound is :data:`COMMIT_TIMEOUT`, on ``commit`` and on an
        execute of COMMIT alike (the gateway's watchdog cuts it there), and a
        cut commit's words name exactly that bound.
        PostgreSQL holds a COMMIT to no statement_timeout
        (finish_xact_command() disables it before CommitTransactionCommand()),
        so deferred triggers run unbounded there: only the watchdog's cancel
        ends them.
        """
        # Step 1: SQLite's aborted transaction: whatever is left of it is rolled back, and a commit is refused
        if self._aborted:
            self._aborted = False
            self._pc.finish(commit=False)
            if commit:
                raise DoorQueryFailure(KIND_ABORTED_COMMIT, _ABORTED_COMMIT)
            return {'inTransaction': self._pc.in_transaction}
        # Step 2: a PostgreSQL COMMIT and its bound: the words of a cut name the bound that
        # applied. The SET LOCAL before it bounds nothing of the COMMIT itself (PostgreSQL disables
        # statement_timeout before it commits, so deferred triggers run under the watchdog's cancel alone); it
        # sends the client check, so a COMMIT whose client the door cut off is ended by the server. The same message
        # clears the session, so a cursor the node declared WITH HOLD is closed before the COMMIT would
        # materialise it and a temporary table does not sit on the pooled server connection: no round trip more. An
        # aborted transaction takes nothing (R10 rolls it back below; the rollback ends what the transaction made)
        if commit and self.dialect == 'postgresql' and self._pc.in_transaction:
            self._timeout = (COMMIT_TIMEOUT, None)
            with self._pc.connection() as conn:
                if not _transaction_aborted(conn):
                    bound = _pg_timeout_statement(COMMIT_TIMEOUT)
                    check = self._checks_client(conn)
                    bound = f'{bound}; {_pg_client_check_statement()}' if check else bound
                    conn.exec_driver_sql(f'{bound}; {SESSION_CLEAR}')
        # Step 3: R10's finish; PostgreSQL's aborted transaction is rolled back there and refused. From a commit's
        # sending on, a memory failure never says rolled back
        if commit:
            self._commit_sent = True
        try:
            self._pc.finish(commit=commit)
        except TransactionAbortedError:
            raise DoorQueryFailure(KIND_ABORTED_COMMIT, _ABORTED_COMMIT) from None
        except ValueError as exc:
            if type(exc) is ValueError and not self._pc.in_transaction:
                raise DoorQueryFailure(KIND_NO_TRANSACTION_WORK, str(exc)) from None
            raise
        return {'inTransaction': self._pc.in_transaction}

    # ---- Cursors ------------------------------------------------------------

    def _cursor_open(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Open a cursor on a query: ``{sql, params, generated, rowMode, timeout}`` -> ``{cursorId, columns}``.

        The cursor reads its whole result through the door's caps, page by
        page (``cursor_fetch``), in one read-only transaction and one snapshot
        from open to close. It runs on a connection of its own, never the
        handle's PipeConnection, so R10's transaction is untouched and the
        cursor does not see its uncommitted writes:

        - PostgreSQL: ``SET TRANSACTION READ ONLY`` (the transaction's first
          statement, as R10's read-only helper opens it) and the door's
          bounds (:func:`_pg_bounds`), then the statement as :meth:`_run` routes it: a query as psycopg2's named cursor
          (``stream_results``: ``DECLARE ... WITHOUT HOLD`` in the
          transaction), a SHOW or EXPLAIN on the plain cursor. Each fetch is a ``FETCH`` under the same timeout.
        - SQLite: the connection's transaction (BEGIN) made query-only, and
          the statement's own cursor; WAL keeps its snapshot. Every fetch runs
          under the timeout's deadline, one row at a time from the driver.

        Bounds: one statement the read rules take (:mod:`.statements`); a
        generated query is refused while the handle's transaction
        is open (R10, under the handle's lock); one cursor per handle
        (:data:`MAX_OPEN_CURSORS_PER_HANDLE`), and none of the binding's C13
        transaction slots, so concurrent reads of an org never wait on each
        other's transactions; its life is
        :data:`MAX_CURSOR_SECONDS` from the open.

        Raises:
            DoorRefusal: The handle's cursor cap.
            DoorQueryFailure: The statement failed (``query``, ``timeout``),
                returns no rows (``query``), or is generated in a transaction.
        """
        # Step 1: the arguments, all checked before anything is sent
        statement = parse_statement(_sql_arg(args), self.dialect)
        refuse_statement(statement, read_path=True, in_transaction=False)
        params = self._params_arg(args)
        row_mode = _row_mode_arg(args)
        timeout = _timeout_arg(args, DEFAULT_READ_TIMEOUT, MAX_TIMEOUT)
        self._timeout = (timeout, MAX_TIMEOUT)
        generated = _flag_arg(args, 'generated')
        # Step 2: under the handle's lock, so a begin cannot land between the check and the open
        with self._pc.held():
            if generated and self._pc.in_transaction:
                raise GeneratedQueryInTransactionError(GENERATED_QUERY_IN_TRANSACTION)
            if len(self._cursors) >= MAX_OPEN_CURSORS_PER_HANDLE:
                raise DoorRefusal(
                    f'This handle already has {MAX_OPEN_CURSORS_PER_HANDLE} cursor open, the most one handle may '
                    'hold at once (MAX_OPEN_CURSORS_PER_HANDLE): read it to its end or close it first.'
                )
            # Step 3: the cursor's own connection and transaction; any failure gives the connection back. A
            # cursor holds none of the binding's transaction slots: one per handle bounds it
            conn: Optional[Connection] = None
            try:
                # The cursor's own connection: a connect failure leaves the handle and its transaction as they are,
                # so the listener drops the DSN and keeps the handle
                try:
                    conn = self._engine.connect()
                except DoorConnectFailure:
                    raise DoorConnectFailure(_CONNECT_FAILED, handle_intact=True) from None
                with self._time_limit(timeout):
                    result = self._declare(conn, statement, params, timeout)
                if not result.returns_rows:
                    result.close()
                    raise DoorQueryFailure(
                        KIND_QUERY, 'A cursor reads the rows of a query, and this statement returns none.'
                    )
                columns = list(result.keys())
                # A setup statement the gate cut (SHOW work_mem's row) fails the open before the cursor is kept
                self._refuse_unseen_flag()
            except BaseException:
                if conn is not None:
                    _discard(conn)
                raise
        # Step 4: recorded under an id of its own
        cursor = _Cursor(
            id=secrets.token_hex(16),
            conn=conn,
            result=result,
            columns=columns,
            row_mode=row_mode,
            timeout=timeout,
            opened=_clock(),
        )
        self._cursors[cursor.id] = cursor
        return {'cursorId': cursor.id, 'columns': columns}

    def _declare(self, conn: Connection, statement: Statement, params: Optional[List[Any]], timeout: float) -> Any:
        """
        Open the cursor's read-only transaction on ``conn`` and run its statement there.

        Args:
            conn: The cursor's own connection.
            statement: The statement.
            params: Its values for ``$1..$n``, bound as the dialect takes them.
            timeout: The statement timeout, in seconds.

        Returns:
            The statement's result, its rows still in the database (PostgreSQL) or the statement (SQLite).
        """
        # PostgreSQL: the READ ONLY transaction and its bounds first, then a query as a named cursor (:meth:`_run`).
        # The same round trip plans the cursor's transaction without JIT (the guard's set-returning function is
        # estimated at 1,000 rows a call, which would put JIT on a query that has none; the transaction holds only
        # this cursor) and reads the session's work_mem, each FETCH's bound
        if self.dialect == 'postgresql':
            # Its life: the server ends the cursor's transaction once it sits idle past
            # MAX_CURSOR_SECONDS, whether or not a fetch or a close ever comes; each fetch sets what is left. All in
            # the one round trip, SHOW work_mem last (its answer is the batch's)
            setups = _pg_read_only_statements(
                timeout,
                check=self._checks_client(conn),
                reset=self._session_reset(conn),
                version=self._pg_version(conn),
            )
            setups[-1] = (
                f'{setups[-1]}; SET LOCAL jit = off; {_pg_idle_statement(MAX_CURSOR_SECONDS)}; {_SHOW_WORK_MEM}'
            )
            shown = None
            for setup in setups:
                shown = conn.exec_driver_sql(setup)
            self._remember_work_mem(conn, shown)
            return self._run(conn, statement, params, read_path=True, in_transaction=False, paging=True)
        # SQLite: the connection's own BEGIN (the engine's begin hook) made query-only; the connection is the cursor's
        # alone and is discarded when the cursor closes, so the pragma is never put back
        conn.exec_driver_sql('PRAGMA query_only = ON')
        return self._run(conn, statement, params, read_path=True, in_transaction=False)

    def _cursor_fetch(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        The cursor's next page: ``{cursorId, maxRows}`` -> ``{rows, done}``.

        A page holds at most ``min(maxRows, MAX_ROWS)`` rows and stops before
        :data:`MAX_RESULT_BYTES`; the rows it could not carry are the next
        page's first, so nothing is lost or cut. ``done`` is true once the
        result is read to its end: at once when the page's FETCH came back
        short, else on the next fetch (an empty page). No row past a full page
        is read to learn the end (that row was read whole, shaped and
        kept uncounted between fetches). The cursor then closes and gives its
        connection back.

        What it holds is counted in the byte pool: each row from its
        first part, at its measured cost (:func:`~.charge.row_charge`); the
        page's rows are handed to the reply (:class:`~.charge.Reply`), counted
        until its frame is written; rows a byte cut left pending stay counted
        at the cursor's gate between fetches (:attr:`_Cursor.held`).

        Raises:
            DoorQueryFailure: ``cursor_gone`` (unknown, ended, past its bound,
                or the database failed mid-fetch, which closes it);
                ``overflow`` for a single row over the byte cap (closes it).
        """
        # Step 1: the cursor and the page's bound: its timeout, never past the cursor's life
        # (MAX_CURSOR_SECONDS from its open)
        cursor = self._cursor_of(args)
        limit = _page_rows_arg(args)
        self._timeout = (cursor.timeout, MAX_TIMEOUT)
        life = MAX_CURSOR_SECONDS - (_clock() - cursor.opened)
        by_life = life < cursor.timeout
        rows: List[Any] = []
        size = 0
        done = False
        # What the cursor's pending rows hold stays counted at its gate; the page is counted as it fills
        dbapi = _dbapi_of(cursor.conn)
        self._pending_held = cursor.held
        # Whether this fetch has read rows from the database: the cursor is past them from then on
        moved = False
        emitted = getattr(cursor.result, 'emitted', 0)
        try:
            with self._time_limit(max(0.001, min(cursor.timeout, life))):
                while True:
                    # Step 2: rows from the database when none are pending, never past the page. Each FETCH is sent
                    # under what is left of this fetch's timeout, itself never past the cursor's life; a
                    # page that fills to maxRows tells the end on the next fetch
                    if not cursor.pending:
                        if len(rows) >= limit:
                            break
                        if getattr(cursor.result, 'ended', False) is True:
                            done = True
                            break
                        want = self._page_batch(limit - len(rows), cursor.result)
                        batch = cursor.result.fetchmany(want)
                        if not batch:
                            done = True
                            break
                        moved = True
                        entries = _entry_bytes(cursor.columns)
                        encode = getattr(cursor.result, 'encode', None)
                        # By index, so nothing (enumerate's reused tuple) keeps a row once it is let go
                        for index in range(len(batch)):
                            raw = batch[index]
                            batch[index] = None
                            # Its cost, reserved at its first part (a chunked row's), and what shaping it added,
                            # moved to the pending row
                            charged = raw if raw.__class__ is _Charged else None
                            # A row whose reply JSON passes the cap is never kept: it can never be sent (the guard
                            # sent it as NULLs, or its JSON passed the cap as it was written)
                            if raw is _OVER_CAP:
                                shaped = None
                            elif encode is not None:
                                shaped = encode(raw, MAX_RESULT_BYTES)
                            else:
                                shaped = _shaped(raw, MAX_RESULT_BYTES)
                            raw = None
                            charge = charged.charge if charged is not None else 0
                            charged = None
                            self._row_held = max(0, self._row_held - charge)
                            if shaped is None:
                                cursor.pending.append((None, MAX_RESULT_BYTES + 1, 0))
                                continue
                            values, row_size = shaped
                            shaped = None
                            row, row_size = _as_row(values, row_size, cursor.columns, entries, cursor.row_mode)
                            values = None
                            held = max(charge, row_size + _ROW_OBJECT_BYTES)
                            cursor.pending.append((row, row_size, held))
                            row = None
                            self._pending_held += held
                            cursor.held = self._pending_held
                        batch = None
                    # Step 3: a full page leaves what is pending for the next fetch
                    if len(rows) >= limit:
                        break
                    # Step 4: the byte cap ends the page before the row that would cross it; a row larger than
                    # the cap by itself cannot be sent at all
                    shaped, row_size, held = cursor.pending[0]
                    if size + row_size > MAX_RESULT_BYTES:
                        if rows:
                            break
                        self._close_cursor(cursor, _CURSOR_ONE_ROW_TOO_LARGE.format(mib=MAX_RESULT_BYTES // 1048576))
                        raise DoorQueryFailure(
                            KIND_OVERFLOW, _CURSOR_ONE_ROW_TOO_LARGE.format(mib=MAX_RESULT_BYTES // 1048576)
                        )
                    cursor.pending.popleft()
                    self._pending_held = max(0, self._pending_held - held)
                    cursor.held = self._pending_held
                    self._page_held += held
                    rows.append(shaped)
                    shaped = None
                    size += row_size
                # Step 4b: a cursor left open ends on the server at its life's end, even if no fetch comes again:
                # its read-only transaction may sit idle no longer than what is left of it
                if not done and self.dialect == 'postgresql':
                    left = MAX_CURSOR_SECONDS - (_clock() - cursor.opened)
                    cursor.conn.exec_driver_sql(_pg_idle_statement(left))
        except DoorQueryFailure as refused:
            # A refusal once this fetch has read rows (a value the reply cannot carry, a json text too large for its
            # caster, a gate gone between a row's parts): the database has moved the cursor past rows the node never
            # gets, so it is never read on. It closes, which frees the handle's cursor slot
            # for the cursor the words suggest, and its next fetch is told why. One the step's own check raised
            # (its one row too large) closed it already. A refusal before anything was read leaves it as it was
            if cursor.id not in self._cursors or not (moved or getattr(cursor.result, 'emitted', 0) != emitted):
                raise
            gone_with = refused.reworded(_CURSOR_FAILED.format(words=str(refused)), KIND_CURSOR_GONE)
            try:
                handed = self._hand_reply(dbapi, self._page_held, refuse=False)
            finally:
                self._close_cursor(cursor, gone_with)
            if rows and handed:
                return {'rows': _reply_rows(rows), 'done': False}
            raise
        except _Flagged as flagged:
            # A FETCH the gate cut: the cursor moved over rows none of which is read, so it is never read
            # again; the rows this page holds were read whole before it and are answered
            if flagged.flag == _FLAG_MEMORY:
                failure: DoorQueryFailure = _memory_failure('cursor', self._memory_limit)
            else:
                failure = DoorQueryFailure(
                    KIND_OVERFLOW, _CURSOR_ONE_ROW_TOO_LARGE.format(mib=MAX_RESULT_BYTES // 1048576)
                )
            # The cursor closes whatever the hand-over does: it is past rows no later fetch may skip
            try:
                handed = self._hand_reply(dbapi, self._page_held, refuse=False)
            finally:
                self._close_cursor(cursor, failure)
            if rows and handed:
                return {'rows': _reply_rows(rows), 'done': False}
            raise failure from None
        except _PartsBroken:
            # A chunked row's parts did not join: the cursor's position is no row's, so it is never read again
            message = _CURSOR_FAILED.format(words='a large row came in parts the door could not join')
            try:
                handed = self._hand_reply(dbapi, self._page_held, refuse=False)
            finally:
                self._close_cursor(cursor, message)
            if rows and handed:
                return {'rows': _reply_rows(rows), 'done': False}
            raise DoorQueryFailure(KIND_CURSOR_GONE, message) from None
        except Exception as exc:
            # Step 5: the database failed mid-fetch (its timeout, or its life's end, among it): the cursor is gone,
            # and says why
            timed_out = self._interrupted or _pg_code(exc) == _PG_QUERY_CANCELED
            if not timed_out and not _is_db_failure(exc):
                self._close_cursor(cursor, _CURSOR_FAILED.format(words='an internal error'))
                raise
            closed = getattr(self, '_cancel_closed', False)
            # The fetch's own timeout after it waited in the byte pool's line is a memory refusal naming the limit
            # that held the wait, in the same kind (memory rule 3); a close's cancel and the cursor's life bound keep
            # their own words. Read before the cursor's close lets its gate go
            waited = self._pool_wait_limit(cursor.timeout) if timed_out and not by_life and not closed else None
            if timed_out:
                words = _cursor_expired() if by_life else _timeout_words(cursor.timeout, MAX_TIMEOUT)
                if closed and not by_life:
                    words = f'{_CANCELLED}.'
            else:
                words = format_db_error(exc)
            message = _CURSOR_FAILED.format(words=words)
            kind = KIND_TIMEOUT if timed_out and self._cancelled and not by_life else KIND_CURSOR_GONE
            gone: Any = message
            if waited is not None:
                gone = DoorMemoryFailure(kind, _waited_words('cursor', waited, cursor.timeout, MAX_TIMEOUT))
                message = str(gone)
            try:
                handed = self._hand_reply(dbapi, self._page_held, refuse=False)
            finally:
                self._close_cursor(cursor, gone)
            # A fetch a cancel cut (the watchdog's, a close's, a binding's end) is answered as that, the cursor
            # named closed: never as a page with done false on a cursor already closed (its rows read so far go with
            # it, as a timeout's do). The fetch's own timeout and the cursor's life bound answer as they did
            if kind == KIND_TIMEOUT:
                raise (gone if waited is not None else DoorQueryFailure(KIND_TIMEOUT, message)) from None
            # Rows this page already holds were read whole (a fetch only runs with none pending, so nothing read
            # is lost): they are answered, and the next fetch is told why the cursor is gone; never with less
            # counted than they hold (the pool could not take the rest, so none is answered)
            if rows and handed:
                return {'rows': _reply_rows(rows), 'done': False}
            raise (gone if waited is not None else DoorQueryFailure(KIND_CURSOR_GONE, message)) from None
        # Step 6: the page's bytes to the reply, counted until its frame is written; read to its end, the
        # cursor closes itself and its connection. The reply is built before the cursor is left open: the cursor is
        # already past these rows, so a failure building it (a MemoryError, say) closes the cursor, and the next
        # fetch is told so, never answered the rows after a page the node never got. A failure
        # after this, in call() or in the listener, closes it the same way (_lose_page, forfeit)
        try:
            self._hand_reply(dbapi, self._page_held, refusal='cursor')
            reply = {'rows': _reply_rows(rows), 'done': done}
        except BaseException:
            self._close_cursor(cursor, _CURSOR_REPLY_LOST.format(why=_WHY_REPLY_FAILED))
            raise
        if done:
            self._close_cursor(cursor, _CURSOR_READ_TO_END)
        return reply

    def _cursor_close(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Close a cursor: ``{cursorId}`` -> ``{}``; one already gone is not an error."""
        cursor = self._cursors.get(_cursor_id_arg(args))
        if cursor is not None:
            self._close_cursor(cursor, _CURSOR_CLOSED)
        return {}

    def _cursor_of(self, args: Dict[str, Any]) -> _Cursor:
        """The open cursor ``cursorId`` names, or ``cursor_gone`` in words saying why it is not."""
        cursor_id = _cursor_id_arg(args)
        cursor = self._cursors.get(cursor_id)
        if cursor is None:
            raise self._gone_failure(cursor_id, _CURSOR_UNKNOWN)
        return cursor

    def _reap_cursors(self) -> None:
        """Close every cursor past :data:`MAX_CURSOR_SECONDS`; its next fetch is told so."""
        now = _clock()
        for cursor in list(self._cursors.values()):
            if now - cursor.opened > MAX_CURSOR_SECONDS:
                self._close_cursor(cursor, _cursor_expired())

    def _gone_failure(self, cursor_id: Any, words: str) -> DoorQueryFailure:
        """
        The ``cursor_gone`` a fetch of a cursor that is no more gets: why it ended, else ``words``.

        A cursor the byte pool closed answers in its memory refusal's words
        and class (``memory``), so every later fetch is told the same.

        Args:
            cursor_id: The cursor's id.
            words: What a cursor this handle has no record of is told.
        """
        gone = self._gone.get(cursor_id)
        if gone is None:
            return DoorQueryFailure(KIND_CURSOR_GONE, words)
        return gone.reworded(str(gone), KIND_CURSOR_GONE)

    def _remember_gone(self, cursor_id: str, failure: DoorQueryFailure) -> None:
        """Remember why a cursor ended, for a late fetch of it; only the last :data:`_GONE_KEPT` are kept."""
        self._gone.pop(cursor_id, None)
        self._gone[cursor_id] = failure
        while len(self._gone) > _GONE_KEPT:
            del self._gone[next(iter(self._gone))]

    def _apply_forfeits(self) -> None:
        """Close each cursor the listener forfeited (:meth:`forfeit`), in its words, before the operation reads a row."""
        # None forfeited, the usual case, takes no lock (a backend built without __init__, as tests do, has none)
        if not getattr(self, '_forfeits', None):
            return
        with self._forfeit_lock:
            forfeits, self._forfeits = self._forfeits, {}
        for cursor_id, failure in forfeits.items():
            self._lose_cursor(cursor_id, failure)

    def _lose_page(self, op: str, args: Dict[str, Any], why: str) -> None:
        """
        A fetch's page that will not be handed over: its cursor is closed in words that say so. Never raises.

        Args:
            op: The operation; only ``cursor_fetch`` moves a cursor.
            args: Its arguments (``cursorId``).
            why: What stopped its rows (:data:`_WHY_REPLY_FAILED`).
        """
        cursor_id = args.get('cursorId') if op == 'cursor_fetch' else None
        if isinstance(cursor_id, str) and cursor_id:
            self._lose_cursor(cursor_id, DoorQueryFailure(KIND_CURSOR_GONE, _CURSOR_REPLY_LOST.format(why=why)))

    def _lose_cursor(self, cursor_id: str, failure: DoorQueryFailure) -> None:
        """
        A cursor whose last page never reached the node, closed, its next fetch told ``failure``. Never raises.

        One still open is closed. One closed already keeps the cause it
        closed for, unless it was read to its end, whose words would say every
        row came: its lost last page makes that untrue, so it is told this.
        One this backend never had (the listener reopened the handle) is
        remembered gone in these words.

        Args:
            cursor_id: The cursor's id.
            failure: Its ``cursor_gone``, in :data:`_CURSOR_REPLY_LOST`'s words.
        """
        cursor = self._cursors.get(cursor_id)
        if cursor is not None:
            self._close_cursor(cursor, failure)
            return
        gone = self._gone.get(cursor_id)
        if gone is None or str(gone) == _CURSOR_READ_TO_END:
            self._remember_gone(cursor_id, failure)

    def _close_cursor(self, cursor: _Cursor, why: Any) -> None:
        """
        Close a cursor: its result, its connection (rolling back its read); remember why. Never raises.

        Args:
            cursor: The cursor.
            why: The words a later fetch of it gets (``cursor_gone``), or the failure that closed it, whose words
                and class (a memory refusal's ``memory``) it gets (:meth:`_gone_failure`).
        """
        if self._cursors.pop(cursor.id, None) is None:
            return
        # Step 1: why it ended, for a late fetch; only the last few are kept
        self._remember_gone(
            cursor.id, why if isinstance(why, DoorQueryFailure) else DoorQueryFailure(KIND_CURSOR_GONE, why)
        )
        # Step 2: the result (PostgreSQL's CLOSE of the named cursor), then the connection and its transaction (its
        # gate ends with it, and gives back what the pending rows held)
        cursor.pending.clear()
        cursor.held = 0
        # A row half read lets go of its buffer now: an exception's traceback may keep the reader a while,
        # and what the row reserved goes back at the operation's end
        parts = getattr(cursor.result, 'parts', None)
        if isinstance(parts, _Parts):
            parts.discard()
        try:
            cursor.result.close()
        except Exception as exc:
            forget_frames(exc)
            _log.debug('database door: closing a cursor result failed (%s)', type(exc).__name__)
        _discard(cursor.conn)

    #: Each operation and its method.
    _OPS: Dict[str, Callable[['DatabaseBackend', Dict[str, Any]], Dict[str, Any]]] = {
        'execute': _execute,
        'read': _read,
        'explain': _explain,
        'schema': _schema,
        'begin': _begin,
        'commit': _commit,
        'rollback': _rollback,
        'cursor_open': _cursor_open,
        'cursor_fetch': _cursor_fetch,
        'cursor_close': _cursor_close,
    }

    # ---- Helpers --------------------------------------------------------------

    @contextmanager
    def _read_scope(self, generated: bool, timeout: float) -> Iterator[Connection]:
        """
        Yield a connection for a read or a plan: read-only, time-limited, its work always rolled back.

        - ``generated``: ``PipeConnection.generated``, refused under the handle's lock while a transaction is open.
        - A transaction open: ``PipeConnection.discarded``, a savepoint in it made read-only for the block.
        - Neither: ``PipeConnection.connection``, made read-only by ``read_only_connection``.

        Args:
            generated: Whether a model wrote the statement.
            timeout: The statement's time limit, in seconds.

        Yields:
            The connection.
        """
        # The deadline is armed innermost, so the session's restore and the savepoint's rollback are never cut short
        with self._pc.held():
            # Step 1: a generated statement never joins the transaction (checked under the lock, R10)
            if generated:
                with self._pc.generated() as conn, self._read_only(conn, timeout) as read_only:
                    with self._time_limit(timeout):
                        yield read_only
            # Step 2: in the transaction, in a savepoint that is always rolled back; never in an aborted one
            elif self._pc.in_transaction:
                self._refuse_if_aborted()
                self._tx_fresh = False
                with self._pc.discarded() as conn, self._read_only_joined(conn, timeout) as read_only:
                    with self._time_limit(timeout):
                        yield read_only
            # Step 3: outside any, in a read-only transaction of its own
            else:
                with self._pc.connection() as conn, self._read_only(conn, timeout) as read_only:
                    with self._time_limit(timeout):
                        yield read_only

    @contextmanager
    def _read_only(self, conn: Connection, timeout: float) -> Iterator[Connection]:
        """
        R10's ``read_only_connection``, with the door's statements for the read's own time limit.

        ``timeout`` is the read's; ``statements`` is :func:`_read_only_statements`,
        since the helper hands a dialect's statements whole seconds and a read's
        timeout may be a fraction of one.
        """
        statements = _read_only_statements(timeout, self._checks_client(conn), self._session_reset)
        with read_only_connection(conn, self.dialect, timeout=timeout, statements=statements) as read_only:
            yield read_only

    @contextmanager
    def _read_only_joined(self, conn: Connection, timeout: float) -> Iterator[Connection]:
        """
        Make a savepoint in the caller's transaction read-only and time-limited for the block.

        PostgreSQL: ``SET LOCAL``s (read-only, the door's bounds) that the savepoint's rollback undoes.
        SQLite: ``PRAGMA query_only``, put back as it was when the block ends
        (the deadline is the progress handler's); a connection that cannot be
        put back is invalidated, and R10 reports the transaction lost.
        """
        # Step 1: PostgreSQL: the savepoint's own settings
        if self.dialect == 'postgresql':
            for statement in _pg_joined_read_only_statements(
                timeout, self._checks_client(conn), self._pg_version(conn)
            ):
                conn.exec_driver_sql(statement)
            yield conn
            return
        # Step 2: SQLite: the connection's flag, read first and put back
        was_query_only = conn.exec_driver_sql('PRAGMA query_only').scalar()
        conn.exec_driver_sql('PRAGMA query_only = ON')
        try:
            yield conn
        finally:
            try:
                conn.exec_driver_sql(f'PRAGMA query_only = {"ON" if was_query_only else "OFF"}')
            except Exception as exc:
                forget_frames(exc)
                _log.debug('database door: could not put query_only back (%s)', type(exc).__name__)
                conn.invalidate()

    def _set_pg_bounds(self, conn: Connection, timeout: float) -> None:
        """
        On PostgreSQL, open a unit of execute: read-write (:data:`_PG_READ_WRITE`), then the door's bounds (:func:`_pg_bounds`).

        First, in the transaction psycopg2's BEGIN opened, the session reset
        (:func:`_pg_session_reset`) and :data:`SESSION_CLEAR`, committed
        (:data:`_PG_RECOMMIT`), so nothing an earlier client of the pooled
        server connection left, a setting or an object, is seen by the node's
        statement, a LISTEN's channel included (``UNLISTEN *`` takes effect
        only at a commit), and the unit's rollback never undoes them.
        Then, in the same message, the unit's own transaction: read-write its
        first statement, so it is set whatever the role's
        default_transaction_read_only, its isolation
        (:func:`transaction_head`), the bounds.
        """
        if self.dialect == 'postgresql':
            bounds = _pg_bounds(timeout, self._checks_client(conn), self._pg_version(conn))
            conn.exec_driver_sql(
                f'{self._session_reset(conn)}; {SESSION_CLEAR}; {_PG_RECOMMIT}; '
                f'{_PG_READ_WRITE}; {transaction_head()}; {bounds}'
            )

    def _refuse_if_aborted(self) -> None:
        """
        Refuse work in a SQLite transaction a timeout aborted, as PostgreSQL refuses it.

        Raises:
            TransactionAbortedError: The handle's transaction is aborted; only a rollback (or a commit, refused) ends it.
        """
        if self._aborted:
            raise TransactionAbortedError(_TRANSACTION_ABORTED)

    def _run(
        self,
        conn: Connection,
        statement: Statement,
        params: Optional[List[Any]],
        *,
        read_path: bool,
        in_transaction: bool,
        max_rows: int = MAX_ROWS,
        rules: str = '',
        paging: bool = False,
    ) -> Any:
        """
        Send the statement with its values, its rows bounded by construction.

        1. How its rows are read. SQLite: as it is (rows one at a time).
           PostgreSQL, on every path (execute, read, cursor), as
           :func:`~ai.common.database.statements.row_route` says, and bounded in
           bytes on the server:

           - a query, and anything it does not place: described (its columns,
             :meth:`_describe`), then through the server-side cursor under
             :func:`~ai.common.database.statements.chunk_guard` (no window, every
             row on the wire bounded, a large row sent in parts), on every path
             (a read's and execute's query were read under the
             cumulative null guard, each large row whole);
           - DML ... RETURNING: wrapped with the cumulative guard and ``LIMIT
             max_rows + 1`` (:func:`~ai.common.database.statements.returning_statement`;
             on a read the READ ONLY transaction refuses it);
           - a node's DECLARE (on execute): its query given the chunk guard,
             NO SCROLL, unless it locks rows, may be simply updatable, is
             BINARY or SCROLL (left as it is, so WHERE CURRENT OF and backward
             fetches keep working); one with neither SCROLL nor NO SCROLL as
             PostgreSQL itself makes it (:meth:`_declare_undeclared`); the
             handle remembers which;
           - a node's FETCH and MOVE: :meth:`_fetch` and :meth:`_move`, in
             logical rows on a guarded cursor, one row at a time on any other;
           - a statement with no rows, or one row of a utility (``SHOW``,
             ``EXPLAIN``): as it is, so a read of those keeps working as it did
             before the doors.

           Every row of every one of them reaches libpq through its
           connection's gate, armed before it is sent with the reply bytes
           left (:meth:`_arm`): the RETURNING guard's crossing row, a row of a
           cursor the door left as written (fetched one at a time: FOR UPDATE
           / SHARE, simply updatable, BINARY, SCROLL, or not declared through
           this handle), CALL's, SHOW's: past the budget, the row comes NULL
           and the statement flagged, and the door refuses it before any row
           of it is read. Under the chunk guard no row on the wire
           passes a chunk, and a row over the cap comes as NULLs.
        2. The driver's text and values from the scanner's tokens
           (:func:`~ai.common.database.statements.driver_sql`), checked as they go
           on the wire (:meth:`_check_wire`), then sent with
           ``exec_driver_sql``: never SQLAlchemy's ``text()``.
        3. A statement ``DECLARE`` refuses is no query: a ``query`` failure
           naming the rule, its unit or savepoint rolled back by the caller.
        4. The RETURNING wrapper refused for the relation's rules
           (:data:`_PG_RULES_IN_WITH`) is sent again unwrapped, as before the
           doors, and is the one statement whose rows are not bounded before
           they are read: ``rules`` says how. :data:`_RULES_SAVEPOINT` (inside
           the node's transaction): the wrapper runs in a savepoint of its own,
           rolled back to on that refusal, so the node's transaction is
           untouched. :data:`_RULES_UNIT`: :class:`_WrapRefused` is raised and
           the caller runs a fresh unit with :data:`_RULES_UNWRAPPED`. ``''``
           (a read, a cursor): the database's refusal is the answer.

        Args:
            conn: The connection, inside the transaction the caller arranged.
            statement: The statement.
            params: Its values for ``$1..$n``.
            read_path: The path's rules (the read, explain and cursor paths') for the wire check.
            in_transaction: Whether the door's own transaction is open, for the wire check.
            max_rows: The most rows the result may hold (RETURNING and FETCH read one more).
            rules: How a wrapper refused for rules is retried (above).
            paging: The door's own cursor: a query gets the chunk guard, not the cumulative one.

        Returns:
            The SQLAlchemy result, or the door's reader of it (the guard's columns left out).

        Raises:
            StatementError: A placeholder past the values, a FETCH count that is no whole number, or the wire text
                is not the statement judged.
            DoorQueryFailure: ``DECLARE`` refused the statement; a node's FETCH over its caps (``overflow``).
            _WrapRefused: ``rules`` is :data:`_RULES_UNIT` and the wrapper was refused for the relation's rules.
        """
        # Step 1: the route, and the statement it sends
        route = ROWS_NONE if self.dialect == 'sqlite' else row_route(statement)
        if route == ROWS_RETURNING and rules == _RULES_UNWRAPPED:
            route = ROWS_NONE
        if route == ROWS_FETCH:
            return self._fetch(conn, statement, max_rows, read_path=read_path, in_transaction=in_transaction)
        # A node's MOVE over a chunk-guarded cursor moves in logical rows (a chunked row's parts are one)
        if route == ROWS_NONE and self.dialect == 'postgresql' and statement.first_keyword == 'move':
            state = self._node_cursors.get(fetch_plan(statement).cursor)
            if state is not None and state.guarded:
                return self._move(conn, statement, state, read_path=read_path, in_transaction=in_transaction)
        suffix = guard_suffix()
        declared: Optional[DeclarePlan] = None
        described: List[str] = []
        mode, names = _PLAIN, None
        sent = statement
        if route == ROWS_RETURNING:
            sent = returning_statement(statement, max_rows + 1, max_bytes=MAX_RESULT_BYTES, suffix=suffix)
            mode = _RUNNING
        elif route == ROWS_CURSOR:
            # The query's columns first (LIMIT 0: nothing of it runs), then the query under the chunk guard; a query
            # of no column needs none
            names, types = self._describe(conn, statement, params, read_path=read_path, in_transaction=in_transaction)
            # Every query (a read's, execute's and the door cursor's) under the chunk guard: its large
            # rows come in parts, from which their JSON is written with no str of them, so each path holds what a
            # door cursor's page holds (2.0x a text's bytes, 3.0x a json's), not psycopg2's str of a whole row beside
            # libpq's two copies of it. The replies are the same bytes. The result's cap is the reply's own: the
            # door refuses past 64 MiB of the JSON the node gets (the cumulative guard refused past 64 MiB of the
            # values' text). One row is still sized by its text here (the chunk guard), so a bytea whose hex passes
            # 64 MiB (above about 32 MiB of data) is refused, as on develop
            if names:
                sent = chunked_query(
                    statement,
                    len(names),
                    cap=MAX_RESULT_BYTES,
                    chunk=_CHUNK_BYTES,
                    suffix=suffix,
                    padded=_padded(types),
                )
                mode = _CHUNKED
        elif route == ROWS_DECLARE and not read_path:
            declared = declare_plan(statement)
            # Neither SCROLL nor NO SCROLL: as PostgreSQL itself makes it
            if declared is not None and declared.wrapped and declared.scroll is None:
                result, described = self._declare_undeclared(
                    conn, statement, params, declared, suffix, in_transaction=in_transaction
                )
                self._note_cursors(conn, statement, declared, suffix, described, in_transaction=in_transaction)
                return _Rows(result)
            if declared is not None and declared.wrapped:
                query = declare_query(statement, declared)
                described, types = self._describe(
                    conn, query, params, read_path=read_path, in_transaction=in_transaction
                )
                if described:
                    sent = declare_statement(
                        statement,
                        declared,
                        len(described),
                        cap=MAX_RESULT_BYTES,
                        chunk=_CHUNK_BYTES,
                        suffix=suffix,
                        padded=_padded(types),
                    )
        # Step 2: the driver's text from the tokens, checked as it goes on the wire
        sql, values = driver_sql(sent, params, self.dialect)
        values = self._check_wire(
            conn, sql, values, sent.first_keyword, read_path=read_path, in_transaction=in_transaction
        )
        options: Dict[str, Any] = dict(_NO_PARAMETERS) if values is None else {}
        if route == ROWS_CURSOR:
            options.update(_PG_CURSOR_OPTIONS)
        if self.dialect == 'postgresql':
            options.update(_RAW_TEXT_OPTION)
        guarded = route == ROWS_RETURNING and rules == _RULES_SAVEPOINT
        if guarded:
            conn.exec_driver_sql(f'SAVEPOINT {_WRAP_SAVEPOINT}')
        # Step 3: sent; DECLARE's refusal names the rule, the rules' refusal of the wrapper is retried unwrapped. A
        # guarded DECLARE is planned with JIT off, and the prior value is back the statement after (the
        # plan's JIT is fixed when it is planned)
        bracketed = route == ROWS_DECLARE and sent is not statement
        if bracketed:
            sql = f'{_JIT_OFF}; {sql}'
        # Armed at its gate: the reply bytes left, and the framing of the rows it may carry
        rows_framed = max_rows + 1 if route == ROWS_RETURNING else 1
        self._arm_next(
            'keep', _framed(rows_framed * (_ROW_FRAMES_PLAIN if route == ROWS_RETURNING else _ROW_FRAMES_MAX))
        )
        try:
            result = conn.exec_driver_sql(sql, values, execution_options=options)
            # The gate's flag of it, before anything else is sent and before any row is read; a server-side
            # cursor's first row came in the same call (SQLAlchemy's first FETCH)
            flag = self._gate_flag(_dbapi_of(conn))
            flag_rows = self._gate_flagged_rows(_dbapi_of(conn))
            if bracketed:
                conn.exec_driver_sql(_JIT_BACK)
        except Exception as exc:
            if route == ROWS_CURSOR and _pg_code(exc) in _PG_NOT_A_CURSOR_QUERY:
                raise _not_a_cursor_query(exc) from None
            if route == ROWS_RETURNING and _rules_refused_wrapper(exc):
                if guarded:
                    conn.exec_driver_sql(f'ROLLBACK TO SAVEPOINT {_WRAP_SAVEPOINT}')
                    conn.exec_driver_sql(f'RELEASE SAVEPOINT {_WRAP_SAVEPOINT}')
                    return self._run(
                        conn,
                        statement,
                        params,
                        max_rows=max_rows,
                        rules=_RULES_UNWRAPPED,
                        read_path=read_path,
                        in_transaction=in_transaction,
                    )
                if rules == _RULES_UNIT:
                    raise _WrapRefused() from None
            raise
        # The plain cursor holds the wrapper's rows already: its savepoint is let go at once
        if guarded:
            conn.exec_driver_sql(f'RELEASE SAVEPOINT {_WRAP_SAVEPOINT}')
        # Step 4: a statement the gate cut is refused before any row of it is read: its rows came NULL. The
        # result is let go first
        if flag is not None:
            _close_result(result)
            result = None
            raise self._flagged_failure(flag, own_read=read_path, in_transaction=in_transaction, moved=flag_rows > 0)
        # Step 5: the handle remembers the cursors the node declared and closed on execute: a declared one
        # with the guard's suffix, its own columns and its identity, so each FETCH can tell it is still the guard's
        if not read_path:
            self._note_cursors(conn, statement, declared, suffix, described, in_transaction=in_transaction)
        # Step 6: every PostgreSQL row is read as raw text and written as the reply's JSON; a server-side
        # cursor's every FETCH is sent under what is left of the operation's deadline, armed at its
        # gate, and its flag looked at before any row of it is read; SQLite's as they come
        if self.dialect == 'postgresql':
            before: Optional[Callable[[int], None]] = None
            after: Optional[Callable[[], None]] = None
            if route == ROWS_CURSOR:
                # Whether a batch of this statement's rows was handed to the door yet (below)
                handed = [paging]

                def bounded(frames: int) -> None:
                    # Before each FETCH psycopg2 sends for the named cursor: the time left, the last batch's rows
                    # consumed (the reservation down to what the operation holds: kept, parts, page), then its
                    # arm. Not before the first of a statement's own: SQLAlchemy's first FETCH (in the execute) left
                    # its rows in its buffer, unread, and they are held until the door has written them (the
                    # settle would give a whole large row back before it was shaped, leaving its copies uncounted).
                    # A door cursor's rows of an earlier operation are its own (paging)
                    self._pg_time_left(conn)
                    if handed[0]:
                        self._gate_settle(_dbapi_of(conn), rows.parts)
                    handed[0] = True
                    self._arm(conn, 'keep', frames)

                def looked() -> None:
                    # After it, before any row of it is read: the gate's flag. A FETCH after the first: rows
                    # of the statement have moved already
                    cut = self._gate_flag(_dbapi_of(conn))
                    if cut is not None:
                        if paging:
                            raise _Flagged(cut)
                        raise self._flagged_failure(cut, own_read=read_path, in_transaction=in_transaction)

                before, after = bounded, looked
            rows = _Rows(result, mode, names if mode != _PLAIN else None, before_fetch=before, after_fetch=after)
            if mode in (_CHUNKED, _FLAGGED):
                rows.sizes.work_mem = self._work_mem(conn)
            # A chunked row's cost reserved at its first part
            rows.on_row = self._row_hook(conn, paging=paging, read_path=read_path, in_transaction=in_transaction)
            return rows
        return result

    def _declare_undeclared(
        self,
        conn: Connection,
        statement: Statement,
        params: Optional[List[Any]],
        declared: DeclarePlan,
        suffix: str,
        *,
        in_transaction: bool,
    ) -> Tuple[Any, List[str]]:
        """
        A node's DECLARE with neither SCROLL nor NO SCROLL, as PostgreSQL itself makes it.

        PostgreSQL makes such a cursor scrollable when its plan can scan
        backward and it locks no row, and answers a backward FETCH of it;
        else NO SCROLL. So the door:

        1. Sends it AS WRITTEN: an error is PostgreSQL's own, the node's
           (outside a transaction block, "DECLARE CURSOR can only be used in
           transaction blocks"), and nothing else is sent. DECLARE plans the
           query and starts its executor; it runs none of it.
        2. Reads ``pg_cursors.is_scrollable`` of it, in the same transaction.
        3. Scrollable: keeps it as written. It is read one row a FETCH, each
           row through its gate's budget, as a SCROLL cursor is, and
           backward fetches work as on develop: an undeclared cursor
           PostgreSQL would let scroll is fetched a row at a time through the
           door; declaring it NO SCROLL makes it fast.
        4. Not scrollable: describes the query (describe, then declare), checks
           the guarded DECLARE on the wire, then, in a savepoint, CLOSEs the
           cursor and DECLAREs the same query under the chunk guard, NO SCROLL,
           planned with JIT off and the prior value back with the RELEASE:
           what PostgreSQL made of it, read in batches. No row of the query has
           run, the transaction is the same, and the name is free after the
           CLOSE. Should that DECLARE fail, the savepoint is rolled back (the
           CLOSE stays: PostgreSQL never undoes one) and the DECLARE sent as
           written again, so the node has what it would have had.

        Returns:
            The last DECLARE's result, and the query's columns when the guard took it (else none: unguarded).
        """
        # Step 1: as written
        result = self._send_node(conn, statement, params, in_transaction=in_transaction)
        # Step 2: what PostgreSQL made of it. Each statement the door adds here is sent under what is left of the
        # operation's deadline, as every FETCH is: the DECLARE as written may have planned a
        # function that lifted the bound
        self._pg_time_left(conn)
        probe = conn.exec_driver_sql(_SCROLLABLE, {'name': declared.cursor})
        self._refuse_flagged(conn, own_read=False, in_transaction=in_transaction)
        found = probe.fetchone() if probe is not None and getattr(probe, 'returns_rows', False) else None
        if found is None or found[0]:
            return result, []
        # Step 3: NO SCROLL: the same query, described, under the chunk guard
        query = declare_query(statement, declared)
        self._pg_time_left(conn)
        described, types = self._describe(conn, query, params, read_path=False, in_transaction=in_transaction)
        if not described:
            return result, []
        wrapped = declare_statement(
            statement,
            declared,
            len(described),
            cap=MAX_RESULT_BYTES,
            chunk=_CHUNK_BYTES,
            suffix=suffix,
            padded=_padded(types),
        )
        sql, values, options = self._node_text(conn, wrapped, params, in_transaction=in_transaction)
        self._pg_time_left(conn)
        conn.exec_driver_sql(f'SAVEPOINT {_REDECLARE_SAVEPOINT}; CLOSE {_cursor_ref(declared.cursor)}; {_JIT_OFF}')
        try:
            result = conn.exec_driver_sql(sql, values, execution_options=options)
        except Exception as caught:
            forget_frames(caught)
            conn.exec_driver_sql(
                f'ROLLBACK TO SAVEPOINT {_REDECLARE_SAVEPOINT}; RELEASE SAVEPOINT {_REDECLARE_SAVEPOINT}'
            )
            return self._send_node(conn, statement, params, in_transaction=in_transaction), []
        conn.exec_driver_sql(f'RELEASE SAVEPOINT {_REDECLARE_SAVEPOINT}; {_JIT_BACK}')
        return result, described

    def _work_mem(self, conn: Connection) -> int:
        """The connection's work_mem in bytes, read once a connection (``SHOW work_mem``)."""
        found = self._work_mems.get(id(conn.connection.dbapi_connection))
        if found is None:
            found = self._remember_work_mem(conn, conn.exec_driver_sql(_SHOW_WORK_MEM))
        return found

    def _remember_work_mem(self, conn: Connection, shown: Any) -> int:
        """Keep the work_mem ``shown`` (a result whose one row is SHOW work_mem's) for the connection; the bytes."""
        row = shown.fetchone() if shown is not None and getattr(shown, 'returns_rows', False) else None
        value = _work_mem_bytes(row[0] if row else None)
        if len(self._work_mems) >= 16:
            self._work_mems.clear()
        self._work_mems[id(conn.connection.dbapi_connection)] = value
        return value

    def _node_text(
        self, conn: Connection, sent: Statement, params: Optional[List[Any]], *, in_transaction: bool
    ) -> Tuple[str, Any, Dict[str, Any]]:
        """A node statement on execute as the driver sends it: its text and values, checked on the wire; its options."""
        sql, values = driver_sql(sent, params, self.dialect)
        values = self._check_wire(conn, sql, values, sent.first_keyword, read_path=False, in_transaction=in_transaction)
        options: Dict[str, Any] = dict(_NO_PARAMETERS) if values is None else {}
        options.update(_RAW_TEXT_OPTION)
        return sql, values, options

    def _send_node(
        self, conn: Connection, sent: Statement, params: Optional[List[Any]], *, in_transaction: bool
    ) -> Any:
        """Send a node statement on execute (:meth:`_node_text`)."""
        sql, values, options = self._node_text(conn, sent, params, in_transaction=in_transaction)
        return conn.exec_driver_sql(sql, values, execution_options=options)

    def _describe(
        self,
        conn: Connection,
        statement: Statement,
        params: Optional[List[Any]],
        *,
        read_path: bool,
        in_transaction: bool,
    ) -> Tuple[List[str], List[Any]]:
        """
        A query's columns and their types, in order: ``SELECT * FROM (<query>) AS rr_q LIMIT 0``.

        Nothing of the query runs. The types are the description's OIDs (None
        each for a driver with none). Its own refusal by the server is the
        query's: a statement that is no query answers as a server-side cursor
        would (:func:`_not_a_cursor_query`).
        """
        sql, values = driver_sql(describe_statement(statement), params, self.dialect)
        values = self._check_wire(conn, sql, values, 'select', read_path=read_path, in_transaction=in_transaction)
        options: Dict[str, Any] = dict(_NO_PARAMETERS) if values is None else {}
        try:
            result = conn.exec_driver_sql(sql, values, execution_options=options)
        except Exception as exc:
            if _pg_code(exc) in _PG_NOT_A_CURSOR_QUERY:
                raise _not_a_cursor_query(exc) from None
            raise
        try:
            names = [str(name) for name in result.keys()]
            description = getattr(getattr(result, 'cursor', None), 'description', None) or []
            types = [column[1] for column in description] if len(description) == len(names) else [None] * len(names)
            return names, types
        finally:
            _close_result(result)

    def _unverify(self, keep: Optional[str] = None) -> None:
        """
        Before a node statement: every node cursor but ``keep`` is no longer verified.

        Any statement but a FETCH or MOVE of a cursor can run a function that
        CLOSEs and OPENs a refcursor under the same name, and a FETCH
        of one cursor can run such a function for another; so each node
        cursor's next FETCH re-reads its identity first (:meth:`_verify`),
        but the one cursor this statement FETCHes or MOVEs, which no
        statement between its FETCHes could have swapped ("cannot drop active
        portal").

        Args:
            keep: The cursor the statement FETCHes or MOVEs, as the statement names it (None: no such cursor).
        """
        for name, state in self._node_cursors.items():
            if name != keep:
                state.verified = False

    def _identity(self, conn: Connection, name: str, *, in_transaction: bool) -> Tuple[Any, Optional[bool]]:
        """
        A node cursor's identity: pg_cursors' creation_time and is_scrollable of the portal under its name.

        A statement of its own, after the statement that declared the cursor
        (never in the DECLARE's message), under what is left of the
        operation's deadline. (None, None) when no portal has the name.

        Raises:
            DoorQueryFailure: The gate cut its row (:meth:`_refuse_flagged`).
        """
        self._pg_time_left(conn)
        found = conn.exec_driver_sql(_CURSOR_IDENTITY, {'name': name})
        self._refuse_flagged(conn, own_read=False, in_transaction=in_transaction)
        row = found.fetchone() if found is not None and getattr(found, 'returns_rows', False) else None
        return (row[0], row[1]) if row else (None, None)

    def _verify(self, conn: Connection, name: str, state: _NodeCursor, *, in_transaction: bool) -> None:
        """
        Before a guarded cursor's first FETCH since another statement ran: is it still the portal the door declared?

        Its identity re-read (:meth:`_identity`) and compared with the one
        read after the door's DECLARE: the same
        creation_time and is_scrollable, and it is verified (its next FETCH
        asks for a batch at once); anything else, and the guard's reading is
        dropped for good: the cursor is read as written, one row a FETCH,
        through the gate's budget. A node that forged the guard's columns
        on a cursor it opened again fails here, whatever its columns.
        """
        created, scrollable = self._identity(conn, name, in_transaction=in_transaction)
        if state.created is not None and created == state.created and scrollable == state.scrollable:
            state.verified = True
            return
        state.guarded = False
        state.verified = False

    def _note_cursors(
        self,
        conn: Connection,
        statement: Statement,
        declared: Optional['DeclarePlan'],
        suffix: str,
        names: List[str],
        *,
        in_transaction: bool,
    ) -> None:
        """
        Remember a cursor a node's DECLARE opened (guarded or not, held or not), and forget one CLOSE ended.

        A cursor no DECLARE of this handle opened (a function's refcursor, a
        DECLARE the door could not read) is not remembered: a FETCH from it is
        read one row at a time. A guarded one keeps the guard's suffix and
        the query's columns, and its identity, read once its DECLARE
        has run (:meth:`_identity`): verified from there, so its first FETCH
        asks for a batch at once; one whose identity cannot be read is never
        read as the guard's.
        """
        first = statement.first_keyword
        if first == 'declare' and declared is not None:
            guarded = declared.wrapped and bool(names)
            state = _NodeCursor(
                guarded=guarded, hold=declared.hold, suffix=suffix if guarded else '', names=list(names)
            )
            self._node_cursors[declared.cursor] = state
            if guarded:
                state.created, state.scrollable = self._identity(conn, declared.cursor, in_transaction=in_transaction)
                state.verified = state.created is not None
                state.guarded = state.verified
        elif first == 'close':
            if statement.word(1) == 'all':
                self._node_cursors.clear()
            elif len(statement) == 2:
                self._node_cursors.pop(statement.name(1), None)

    def _refuse_rewind(self, conn: Connection, statement: Statement, state: _NodeCursor) -> None:
        """
        On a server before 15, refuse a FETCH or MOVE that would rewind a cursor the door declared NO SCROLL.

        PostgreSQL 15 refuses to rewind a NO SCROLL cursor (FIRST past the
        first row, ABSOLUTE to or before where it stands); 14 and earlier
        rewind it, which would leave the door's count of where it stands
        (:attr:`_NodeCursor.position`) stale. So on those servers the door
        answers what 15 answers, in its words, and sends nothing: the
        cursor and the transaction are as they were. Every other move the
        door does not make in logical rows (PRIOR, BACKWARD, LAST, a count of
        0 on a row) scans backward, which every version refuses itself.

        Raises:
            DoorQueryFailure: ``query``, PostgreSQL 15's own sentence.
        """
        version = self._server_versions.get(id(_dbapi_of(conn)), 0)
        if not version or version >= _NO_SCROLL_REWIND_REFUSED:
            return
        word = statement.word(1)
        if word not in ('first', 'absolute'):
            return
        target = 1 if word == 'first' else _signed_count(statement, 2)
        if target is None or target < 0:
            return
        if state.position > 0 or state.ended:
            raise DoorQueryFailure(KIND_QUERY, _PG_SCAN_FORWARD)

    def _fetch(
        self, conn: Connection, statement: Statement, max_rows: int, *, read_path: bool, in_transaction: bool
    ) -> Any:
        """
        A node's FETCH, its rows read within the caps whatever its count.

        - A cursor the node declared through this handle and the door guarded
          (:func:`~ai.common.database.statements.declare_statement`: the chunk
          guard, NO SCROLL): read in LOGICAL rows, one a source row
          (:meth:`_logical`): a count or ALL (held to ``max_rows + 1``), NEXT,
          and FIRST, ABSOLUTE or RELATIVE forward by passing over the rows
          before (:func:`_logical_steps`). A backward move is sent as written:
          PostgreSQL refuses it on a NO SCROLL cursor, as it would without the
          door on a cursor whose plan cannot scan backward (before 15, a
          rewind is refused by the door in 15's words, :meth:`_refuse_rewind`).
        - Any other cursor (FOR UPDATE / SHARE, simply updatable, BINARY,
          SCROLL, one the door did not see declared, or one whose identity
          no longer matches): sent one row at a time, a count or ALL as
          FETCHes of one row in its direction (correctness: where it stands
          is always known). Each row on the wire is bounded by its gate's
          budget: the reply bytes left, at 1.5 wire bytes each; past it
          the row comes NULL and flagged, and the FETCH answers ``overflow``
          before any row of it is read, the cursor one row on.

        Every row is written as the reply will carry it (its JSON),
        and the read stops at the cap; each is written once, and carried to
        :meth:`_collect` as written (:class:`_FetchedRows`). Every FETCH goes
        through :meth:`_send_fetch`, under what is left of the operation's
        deadline.

        Returns:
            The rows, read as one result.

        Raises:
            DoorQueryFailure: ``overflow`` past :data:`MAX_RESULT_BYTES` (more rows than ``max_rows`` are seen by
                :meth:`_collect` as its overflow); a guarded cursor left inside a row is closed and named
                (:meth:`_logical`); a FETCH the gate cut (:meth:`_flagged_failure`).
        """
        plan = fetch_plan(statement)
        state = self._node_cursors.get(plan.cursor)
        if state is not None and state.guarded:
            steps = _logical_steps(statement, plan, state.position)
            if steps is not None:
                skip, take = steps
                self._logical(
                    conn,
                    plan,
                    state,
                    skip,
                    keep=False,
                    max_rows=max_rows,
                    read_path=read_path,
                    in_transaction=in_transaction,
                )
                kept, _, columns = self._logical(
                    conn,
                    plan,
                    state,
                    take,
                    keep=True,
                    max_rows=max_rows,
                    read_path=read_path,
                    in_transaction=in_transaction,
                )
                return _FetchedRows(columns, kept)
            self._refuse_rewind(conn, statement, state)
            # A move _logical_steps does not take (a backward one) is sent as written; its rows are read as the
            # guard's only once the cursor's identity is checked, as every guarded FETCH's are:
            # column names alone never make a portal the door's
            if state.guarded and not state.verified:
                self._verify(conn, plan.cursor, state, in_transaction=in_transaction)
        rows: List[Any] = []
        columns: Optional[List[str]] = None
        size = 0
        wanted = 1 if plan.one_row else min(plan.rows if plan.rows is not None else max_rows + 1, max_rows + 1)
        while len(rows) < wanted:
            # Step 1: one row on the wire: the statement itself, or one row of its count in its direction, its row
            # bounded by the gate (a guarded cursor's backward move comes here too: PostgreSQL refuses it on the NO
            # SCROLL cursor)
            text = statement.text if plan.one_row else fetch_text(plan, 1)
            guarded = state is not None and state.guarded
            result = self._send_fetch(conn, text, read_path, in_transaction, frames=_framed(_ROW_FRAMES_MAX))
            try:
                # Step 2: the gate's flag before any row is read: the FETCH moved its row
                flag = self._gate_flag(_dbapi_of(conn))
                if flag is not None:
                    moved = bool(rows) or self._gate_flagged_rows(_dbapi_of(conn)) > 0
                    failure = self._flagged_failure(
                        flag, own_read=read_path, in_transaction=in_transaction, moved=moved
                    )
                    if state is None:
                        raise failure
                    # The rows the FETCH moved: its tag's count, never the one NULL row the gate let through; the
                    # refusal says the cursor moved
                    moved = self._gate_flagged_count(_dbapi_of(conn), result.rowcount)
                    state.position += moved
                    raise _cursor_moved(failure, plan.cursor, moved)
                # Read as the guard's only while its columns are the guard's
                own = guarded and state is not None and list(result.keys()) == state.guard_names()
                reader = _Rows(result, _CHUNKED, state.names) if own and state is not None else _Rows(result)
                reader.on_row = self._row_hook(conn, paging=False, read_path=read_path, in_transaction=in_transaction)
                fetched = reader.fetchall()
                columns = columns if columns is not None else reader.keys()
            finally:
                _close_result(result)
            # Step 3: each row written as the reply carries it, the cap checked as it is reached; the
            # connection's reservation then set down to what the operation keeps
            size = self._keep(fetched, rows, columns, size, reader)
            self._gate_settle(_dbapi_of(conn))
            if plan.one_row or len(fetched) < 1:
                break
        return _FetchedRows(columns or [], rows)

    def _keep(self, fetched: List[Any], rows: List[Any], columns: Optional[List[str]], size: int, reader: Any) -> int:
        """
        Add each row fetched to ``rows`` as the reply's JSON, sized, the cap checked as it is reached.

        Each row is written once (:meth:`_Rows.encode`), and kept as its
        fragments and their size, which :meth:`_collect` takes as they are
        (:attr:`_FetchedRows.shaped`). A row past the
        cap is let go before the refusal is raised: nothing
        the traceback keeps holds it.
        """
        # By index, each row let go as it is written; a chunked row's cost stays counted with what is kept
        for index in range(len(fetched)):
            row = fetched[index]
            fetched[index] = None
            # Its cost at its first part and what shaping it added, read once it is written
            charged = row if row.__class__ is _Charged else None
            shaped = None if row is _OVER_CAP else reader.encode(row, MAX_RESULT_BYTES - size)
            row = None
            charge = charged.charge if charged is not None else 0
            charged = None
            self._row_held = max(0, self._row_held - charge)
            if shaped is None or size + shaped[1] + _key_bytes(columns) > MAX_RESULT_BYTES:
                row = shaped = None
                fetched.clear()
                raise _too_many_bytes()
            size += shaped[1] + _key_bytes(columns)
            self._kept_extra += max(0, charge - shaped[1])
            rows.append(shaped)
            shaped = None
            self._kept = size
        return size

    def _move(
        self, conn: Connection, statement: Statement, state: _NodeCursor, *, read_path: bool, in_transaction: bool
    ) -> Any:
        """
        A node's MOVE over a guarded cursor, in logical rows: a raw MOVE would stop inside a row.

        The same moves as a FETCH (:func:`_logical_steps`), the rows passed
        over and not kept (each FETCH in the gate's pass mode); its
        count is PostgreSQL's MOVE count in logical rows (the rows a count or
        ALL moved over; 1 or 0 for a one-row direction). A backward MOVE is
        sent as written, for PostgreSQL's own refusal of it on a NO SCROLL
        cursor (before 15, a rewind is the door's refusal in 15's words).
        """
        plan = fetch_plan(statement)
        steps = _logical_steps(statement, plan, state.position)
        if steps is None:
            self._refuse_rewind(conn, statement, state)
            self._check_wire(conn, statement.text, None, 'move', read_path=read_path, in_transaction=in_transaction)
            self._pg_time_left(conn)
            return conn.exec_driver_sql(statement.text, None, execution_options=dict(_NO_PARAMETERS))
        skip, take = steps
        self._logical(
            conn, plan, state, skip, keep=False, max_rows=MAX_ROWS, read_path=read_path, in_transaction=in_transaction
        )
        _, moved, _ = self._logical(
            conn, plan, state, take, keep=False, max_rows=MAX_ROWS, read_path=read_path, in_transaction=in_transaction
        )
        return _Moved(moved)

    def _logical(
        self,
        conn: Connection,
        plan: Any,
        state: _NodeCursor,
        count: Optional[int],
        *,
        keep: bool,
        max_rows: int,
        read_path: bool,
        in_transaction: bool,
    ) -> Tuple[List[Any], int, List[str]]:
        """
        ``count`` logical rows forward from a guarded node cursor (None: to its end), kept or passed over.

        Each FETCH asks for no more rows on the wire than logical rows are
        still wanted (a source row is one row on the wire or more), at most
        :func:`_chunk_fetch_rows`, and no more than :class:`_Sizes` allows by
        the rows seen so far (work_mem, and :data:`BATCH_WIRE_BYTES`), so the
        cursor never moves past the rows asked for, one FETCH's wire bytes
        stay within the cap, and its result stays under work_mem; a row a
        FETCH cut inside is finished by FETCHes of its remaining parts. A
        cursor not verified since another statement ran (:attr:`_NodeCursor.verified`)
        has its identity re-read first (:meth:`_verify`): a match asks for a
        batch at once; a mismatch, and the cursor is read as written, one row
        a FETCH, through the gate, from then on. Kept rows are held to
        ``max_rows + 1`` and the byte cap; a cap passed while a later
        row of the FETCH is half read drains that row (:meth:`_drain`), so
        the cursor stays open at a row's end. Rows passed over (``keep``
        False: a MOVE, the rows before a FETCH ABSOLUTE or RELATIVE) hold
        nothing: each such FETCH goes in the gate's pass mode (every column
        over 1 KiB NULL, never flagged), a chunked row's parts are
        counted, never joined (a NULL part among them), and nothing is done
        with a whole row (:data:`_PASSED`), so the memory is one FETCH's and
        no result cap applies. The cursor's logical position follows.

        A FETCH the gate cut is refused before any row of it is read:
        on a cursor read as written, one row on; on a guarded one,
        whose rows on the wire are not its logical rows, where it stands is
        not known, so it is closed and named (in the node's transaction, a
        cut for memory aborts the transaction, and the cursor goes with it).

        Returns:
            The rows kept, the logical rows moved over, and the columns (the result's own once it is not the
            guard's).

        Raises:
            DoorQueryFailure: Past a cap (the cursor open, at a row's end); a FETCH the gate cut; or, the cursor
                left inside a row (a database error, parts that do not join, a drain that failed), the cursor
                closed and named.
        """
        columns = list(state.names)
        parts = _Parts(keep=keep)
        rows: List[Any] = []
        size = done = 0
        wanted = count if not keep else min(count if count is not None else max_rows + 1, max_rows + 1)
        fetch_rows = _chunk_fetch_rows(len(columns))
        if state.sizes is None:
            state.sizes = _Sizes(len(columns), self._work_mem(conn))
        sizes = state.sizes
        mode = 'keep' if keep else 'pass'
        closed = False
        try:
            while True:
                if parts.open:
                    ask = min(parts.left, fetch_rows, sizes.rows())
                elif wanted is not None and done >= wanted:
                    break
                else:
                    # A cursor another statement may have swapped is looked at first; then a batch, or one row
                    # once it is known not to be the guard's
                    if state.guarded and not state.verified:
                        self._verify(conn, plan.cursor, state, in_transaction=in_transaction)
                    left = fetch_rows if wanted is None else wanted - done
                    ask = min(left, fetch_rows, sizes.rows()) if state.guarded else 1
                frames = _framed(ask * _chunk_row_wire(len(columns))) if state.guarded else _framed(_ROW_FRAMES_MAX)
                result = self._send_fetch(
                    conn,
                    f'FETCH FORWARD {ask} FROM {_cursor_ref(plan.cursor)}',
                    read_path,
                    in_transaction,
                    mode=mode,
                    frames=frames,
                )
                try:
                    # The gate's flag before any row is read
                    flag = self._gate_flag(_dbapi_of(conn))
                    if flag is not None:
                        if not keep and flag == _FLAG_MEMORY:
                            # Rows passed over (a MOVE's, those before a FETCH ABSOLUTE) that waited for the pool
                            # past the deadline: the pool's wait is never the node's transaction's, which stays
                            # open; the cursor alone answers for it
                            failure = _memory_failure('passed', self._memory_limit)
                        else:
                            moved = done > 0 or self._gate_flagged_rows(_dbapi_of(conn)) > 0
                            failure = self._flagged_failure(
                                flag, own_read=read_path, in_transaction=in_transaction, moved=moved
                            )
                        if not state.guarded:
                            # The rows the FETCH moved: its tag's count, never the one NULL row let through
                            moved = self._gate_flagged_count(_dbapi_of(conn), result.rowcount)
                            state.position += moved
                            raise _cursor_moved(failure, plan.cursor, moved)
                        closed = True
                        self._close_unplaced(conn, plan.cursor, failure)
                    own = state.guarded and list(result.keys()) == state.guard_names()
                    if state.guarded and not own:
                        if parts.open:
                            raise _PartsBroken()
                        state.guarded = False
                    # The guard's columns: no statement but this cursor's own FETCHes runs before its next FETCH
                    # unless _unverify clears this
                    state.verified = own
                    reader = _Rows(result, _CHUNKED, columns, parts, sizes) if own else _Rows(result)
                    reader.on_row = self._row_hook(
                        conn, paging=False, read_path=read_path, in_transaction=in_transaction
                    )
                    if not own:
                        columns = reader.keys()
                    try:
                        fetched = reader.fetchall()
                    except DoorQueryFailure as failure:
                        if own and not parts.open:
                            # A whole row refused as it was made (its text's reservation): the FETCH moved past
                            # rows the door did not count, so the cursor is closed and named
                            closed = True
                            self._close_unplaced(conn, plan.cursor, failure)
                        raise
                    emitted = reader.emitted if own else len(fetched)
                finally:
                    _close_result(result)
                done += len(fetched)
                state.position += len(fetched)
                if keep:
                    try:
                        size = self._keep(fetched, rows, columns, size, reader)
                    except DoorQueryFailure:
                        # Past the cap with a later row of the FETCH half read: that row is read to its end and
                        # dropped, so the cursor stands at a row's end and stays open
                        if parts.open:
                            self._drain(conn, plan, state, parts, fetch_rows, read_path, in_transaction)
                        raise
                # The batch is consumed: the reservation set down to what the operation holds (its kept rows and a
                # chunked row's parts in progress; 0 passed over)
                self._gate_settle(_dbapi_of(conn), parts)
                if emitted < ask:
                    # Its end: PostgreSQL's position is past the last row
                    if parts.open:
                        raise _PartsBroken()
                    if not state.ended:
                        state.ended = True
                        state.position += 1
                    break
        except BaseException as exc:
            if not closed and (parts.open or isinstance(exc, _PartsBroken)):
                self._close_inside_row(conn, plan.cursor, exc)
            raise
        return rows, done, columns

    def _drain(
        self,
        conn: Connection,
        plan: Any,
        state: _NodeCursor,
        parts: _Parts,
        fetch_rows: int,
        read_path: bool,
        in_transaction: bool,
    ) -> None:
        """
        Read the half-read row's remaining parts and drop them, so the cursor stands at the row's end (fix A).

        FETCHes of at most ``fetch_rows``, in the gate's pass mode, each part
        counted and dropped (no join; a NULL part is counted too). The row
        counts as passed: the cursor's position is one past it.

        Raises:
            _PartsBroken: The parts do not follow, or the gate cut a FETCH (the caller closes the cursor and names
                it).
        """
        parts.discard()
        while parts.open:
            ask = min(parts.left, fetch_rows, state.sizes.rows() if state.sizes is not None else fetch_rows)
            result = self._send_fetch(
                conn,
                f'FETCH FORWARD {ask} FROM {_cursor_ref(plan.cursor)}',
                read_path,
                in_transaction,
                mode='pass',
                frames=_framed(ask * _chunk_row_wire(len(state.names))),
            )
            try:
                if self._gate_flag(_dbapi_of(conn)) is not None or list(result.keys()) != state.guard_names():
                    raise _PartsBroken()
                reader = _Rows(result, _CHUNKED, state.names, parts, state.sizes)
                passed = reader.fetchall()
                emitted = reader.emitted
            finally:
                _close_result(result)
            state.position += len(passed)
            # Its parts dropped: nothing of them stays reserved
            self._gate_settle(_dbapi_of(conn))
            if emitted < ask and parts.open:
                raise _PartsBroken()

    def _close_unplaced(self, conn: Connection, name: str, failure: DoorQueryFailure) -> None:
        """
        A guarded node cursor a FETCH the gate cut moved by rows on the wire the door could not read: closed.

        Its rows on the wire are not its logical rows (a large row comes in
        parts), so where it stands is not known: it is forgotten and closed,
        never read again at a wrong place. In the node's transaction a cut
        for memory aborted it (``aborted``): the cursor goes with it.

        Raises:
            DoorQueryFailure: ``failure``, the cursor named.
        """
        self._node_cursors.pop(name, None)
        if failure.kind != KIND_ABORTED:
            try:
                conn.exec_driver_sql(f'CLOSE {_cursor_ref(name)}')
            except Exception as caught:
                # The cursor is forgotten either way; the failure that stopped it is the one raised
                forget_frames(caught)
                pass
        words = (
            f'The cursor "{name}" was closed: the rows that FETCH moved over could not be read, so where it stands is '
            'not known; declare it again to read on.'
        )
        raise failure.reworded(f'{failure} {words}') from None

    def _close_inside_row(self, conn: Connection, name: str, exc: BaseException) -> None:
        """
        A node's cursor the door left inside a chunked row: closed and forgotten, never reused.

        Raises:
            DoorQueryFailure: Naming the cursor, in the kind of the door's own failure (``cursor_gone`` for parts
                that did not join); a database error is raised as it is by the caller (the transaction is aborted,
                and the cursor with it).
        """
        self._node_cursors.pop(name, None)
        if _is_db_failure(exc):
            return
        try:
            conn.exec_driver_sql(f'CLOSE {_cursor_ref(name)}')
        except Exception as caught:
            # The cursor is forgotten either way; the failure that stopped it is the one raised
            forget_frames(caught)
            pass
        words = (
            f'The cursor "{name}" stopped inside a row (the door reads a large row in parts) and was closed; '
            'declare it again to read on.'
        )
        if isinstance(exc, DoorQueryFailure):
            raise exc.reworded(f'{exc} {words}') from None
        raise DoorQueryFailure(KIND_CURSOR_GONE, words) from None

    def _send_fetch(
        self,
        conn: Connection,
        text: str,
        read_path: bool,
        in_transaction: bool,
        *,
        mode: str = 'keep',
        frames: int = 0,
    ) -> Any:
        """
        One FETCH the door sends for a node's FETCH or MOVE, checked on the wire (it carries no values), read raw.

        Every such FETCH (a logical row's, a drain's, an unwrapped cursor's
        one row) is sent under what is left of its operation's deadline
        (:meth:`_pg_time_left`), so a node's FETCH the door
        splits into many FETCHes is bounded as one statement, and cut at
        once after :meth:`cancel`; and armed at its gate: ``pass`` for
        rows the door passes over (a MOVE's, the rows before a FETCH
        ABSOLUTE, a drain: each column over 1 KiB comes NULL, nothing
        flagged), ``keep`` with the reply bytes left otherwise.
        """
        self._check_wire(conn, text, None, 'fetch', read_path=read_path, in_transaction=in_transaction)
        self._pg_time_left(conn)
        self._arm_next(mode, frames)
        return conn.exec_driver_sql(text, None, execution_options={**_NO_PARAMETERS, **_RAW_TEXT_OPTION})

    def _check_wire(
        self, conn: Connection, sql: str, values: Any, keyword: str, *, read_path: bool, in_transaction: bool
    ) -> Any:
        """
        Scan the text exactly as the driver will send it: one statement, the one judged, the path's rules.

        PostgreSQL with values: psycopg2's ``mogrify`` of the text, the values
        quoted in place as psycopg2 sends them (no round trip). Otherwise the
        text itself: psycopg2 sends text with no values as written, and
        sqlite3 binds its values apart from the text. The rules are the ones
        the statement was judged by on its path, so a value that continues a string
        never carries anything onto the wire the rules did not see.

        A bound list of :data:`~ai.egress.doors.prequote.PREQUOTE_ELEMENTS`
        elements or more is first written by the door itself, in chunks that
        give up the interpreter and look at the deadline, into the bytes
        psycopg2 would write (:func:`~ai.egress.doors.prequote.prequote_values`):
        psycopg2's one C call on a frame-sized list holds the
        interpreter, and every other door call with it, while it runs. Those
        values are the ones returned and sent: the same bytes, written apart.

        The check mogrifies :func:`~ai.common.database.statements.wire_check_values`
        of the values (each bound list of only numbers, bools and NULLs stood
        in for by one element: its length cannot change the statement's
        shape, and scanning it whole would cost time in its length). The
        writing and the scan run to the operation's deadline
        (:attr:`_pg_deadline`, on :func:`_op_clock`): past it the operation
        answers ``timeout`` in its ordinary words; nothing was sent, so no
        transaction changed.

        Args:
            conn: The connection the statement goes on.
            sql: The driver's text.
            values: Its values, or None.
            keyword: The first keyword of the statement the door judged.
            read_path: Whether the path is a read's (the read, explain and cursor rules).
            in_transaction: Whether the door's own transaction is open.

        Returns:
            The values to send: the node's own, each large list written as psycopg2 writes it.

        Raises:
            StatementError: The wire text is not one statement with that first keyword, or the rules refuse it.
            DoorQueryFailure: ``timeout``: the check ran past the operation's deadline (nothing was sent).
        """
        wire: Any = sql
        # The session reads '...' as the scanner did, or nothing is sent on it
        if self.dialect == 'postgresql':
            _require_conforming_strings(conn.connection.dbapi_connection)
        if self.dialect == 'postgresql' and values is not None:
            dbapi = conn.connection.dbapi_connection
            values = prequote_values(values, dbapi, self._before_deadline)
            cursor = dbapi.cursor()
            try:
                wire = cursor.mogrify(sql, wire_check_values(wire_values(values)))
            finally:
                cursor.close()
            if isinstance(wire, (bytes, bytearray)):
                wire = bytes(wire).decode('utf-8')
        try:
            one_wire_statement(
                wire,
                self.dialect,
                keyword,
                read_path=read_path,
                in_transaction=in_transaction,
                deadline=self._pg_deadline,
                clock=_op_clock,
            )
        except WireCheckTimedOut:
            seconds, ceiling = self._timeout
            raise DoorQueryFailure(KIND_TIMEOUT, _timeout_words(seconds, ceiling)) from None
        return values

    def _before_deadline(self) -> None:
        """
        Stop work on the operation's statement once its deadline has passed (nothing was sent).

        Raises:
            DoorQueryFailure: ``timeout``, in the operation's ordinary words.
        """
        if self._pg_deadline is not None and _op_clock() >= self._pg_deadline:
            seconds, ceiling = self._timeout
            raise DoorQueryFailure(KIND_TIMEOUT, _timeout_words(seconds, ceiling))

    def _batch(self, rows_left: int, size: int, largest: int, seen: int) -> int:
        """
        How many rows the next fetch may ask the driver for.

        For a result whose bytes the server bounds as a whole (the cumulative
        guard: a read, execute, RETURNING), so the batch decides only round
        trips (the R386 residual is gone). SQLite: one, so every
        row is checked before the next is read. PostgreSQL, as the graph and
        vector doors fetch: one until a row is seen, and one for good once any
        row passed :data:`FETCH_ROW_THRESHOLD`; else no more rows than the
        bytes left hold at the largest row seen so far, at most
        :data:`_FETCH_BATCH`, the rows left and :data:`BATCH_WIRE_BYTES`
        at that row.

        Args:
            rows_left: Rows the result may still take, one past its cap included.
            size: Bytes taken so far.
            largest: The largest row seen so far, in bytes.
            seen: Rows read so far.

        Returns:
            The batch size, at least 1.
        """
        if self.dialect == 'sqlite' or seen <= 0 or largest > FETCH_ROW_THRESHOLD:
            return 1
        held = (MAX_RESULT_BYTES - size) // max(largest, 1)
        return max(1, min(_FETCH_BATCH, rows_left, held, BATCH_WIRE_BYTES // max(largest, 1)))

    def _page_batch(self, rows_left: int, result: Any) -> int:
        """
        How many rows on the wire the door's cursor may fetch next.

        A chunk-guarded result (:class:`_Rows`): at most its
        :attr:`_Rows.fetch_rows` (one FETCH's wire bytes within the cap,
        :func:`_chunk_fetch_rows`), and no more than the rows the page may
        still take: a source row is one row on the wire or more, so the page
        never moves the cursor past the rows it asks for. And no more than
        the session's work_mem holds by the rows seen so far
        (:meth:`_Sizes.rows`): the first FETCH of the cursor is one row. One
        row on SQLite, and for a result the door does not guard (a SHOW).

        Args:
            rows_left: Rows the page may still take, one past its cap included.
            result: The cursor's result.

        Returns:
            The batch size, at least 1.
        """
        if self.dialect == 'sqlite' or not getattr(result, 'chunked', False):
            return 1
        return max(1, min(rows_left, result.fetch_rows, result.sizes.rows()))

    @contextmanager
    def _time_limit(self, timeout: float) -> Iterator[None]:
        """
        Arm the block's deadline: SQLite's progress handler's, and the time left every PostgreSQL FETCH is sent under.

        PostgreSQL's bound for the block's first statements is the ``SET
        LOCAL statement_timeout`` sent as it starts; :meth:`_pg_time_left`
        sends it again with what is left of the same deadline.
        Each gate's waits for the byte pool end at the same deadline, for a
        statement the door arms and one it does not (psycopg2's BEGIN, the
        first FETCH of a server-side cursor SQLAlchemy sends itself).
        """
        self._deadline = time.monotonic() + timeout
        self._pg_deadline = _op_clock() + timeout
        self._gates_default(self._deadline)
        try:
            yield
        finally:
            self._deadline = None
            self._pg_deadline = None
            self._gates_default(None)

    def _pg_time_left(self, conn: Connection) -> None:
        """
        Before a PostgreSQL FETCH: bound it by what is left of its operation's deadline.

        Every FETCH would otherwise run under the whole timeout the
        operation's first ``SET LOCAL`` gave, afresh (an operation of many
        FETCHes had no bound at all), or under none, once a function the
        query ran set ``statement_timeout`` to 0. Past the deadline it is
        1 ms, and the server cancels the FETCH as a timeout; so it is once
        :meth:`cancel` stopped the operation, so a loop of FETCHes (a page,
        a node's FETCH in logical rows, a drain) ends at its next FETCH
        whether or not the gate's cancel landed. Nothing outside a deadline
        (:meth:`_time_limit`), and nothing on SQLite.

        Every FETCH the door sends goes through here: the door's own
        cursor's (its ``before_fetch``, :class:`_Rows`), a read's, and each
        one a node's FETCH or MOVE turns into (:meth:`_send_fetch`: the
        logical rows, the drain, the one-row FETCHes of an unwrapped cursor),
        and the statements around a node's DECLARE that the door adds (the
        scrollable probe, the re-DECLARE, the identity read).

        Args:
            conn: The connection the FETCH goes on: the handle's, or a cursor's own.
        """
        deadline = self._pg_deadline
        if deadline is None or self.dialect != 'postgresql':
            return
        left = 0.0 if self._cancelled else max(0.0, deadline - _op_clock())
        # The memory settings put back too: a sort or a hash a FETCH starts reads them as it starts
        conn.exec_driver_sql(f'{_pg_memory_pins(self._pg_version(conn))}; {_pg_timeout_statement(left)}')

    def _init_operation_state(self) -> None:
        """
        The state an operation's deadline, the gates and :meth:`cancel` keep.

        ``_live``: every PostgreSQL DB-API connection the engine opened that
        may still be open (the handle's and each cursor's), pruned as new
        ones come; ``_gates``: each one's gate, by the connection's identity;
        ``_closed_gates``: the gates of connections that closed while the
        operation ran, closed at its end, so its reply's rows are still
        handed over from them (:meth:`_close_gate`);
        ``_running`` and ``_finished``: whether an operation runs, and an
        event set when none does; ``_op_seq``: which one; ``_cancelled``: it
        was cancelled (SQLite's progress handler stops it);
        ``_cancel_pending``: a cancel that found no operation running, kept
        for the next; ``_commit_sent``: the running unit's COMMIT
        went out; ``_pg_deadline``: the deadline every PostgreSQL FETCH is
        bounded by (:meth:`_pg_time_left`); ``_kept``: the reply bytes the
        operation keeps so far, which each arm leaves out; ``_page_held``:
        the bytes of the door cursor's page being read (its rows so far),
        which the gate's reservation is settled to beside ``_kept``;
        ``_arm_spec``: the arm the door set for the next statement;
        ``_op_flag``: a gate's flag no reader has refused yet;
        ``_memory_limit``: the limit that held the operation's latest memory
        refusal at a gate (``memory`` rule 8), which its words name.
        """
        self._cancel_lock = threading.Lock()
        self._live: List[Any] = []
        self._gates: Dict[int, Any] = {}
        self._closed_gates: Dict[int, Any] = {}
        self._running = False
        self._finished = threading.Event()
        self._finished.set()
        self._op_seq = 0
        self._cancelled = False
        self._cancel_pending = False
        self._commit_sent = False
        self._pg_deadline: Optional[float] = None
        self._kept = 0
        self._page_held = 0
        # What the operation's kept rows hold beyond their bytes (their charge at their first part), the
        # rows charged and not yet placed, the running cursor's pending rows, the connection the reply's rows were
        # counted at, and the reply's charge taken so far
        self._kept_extra = 0
        self._row_held = 0
        self._pending_held = 0
        self._reply_dbapi: Any = None
        self._reply_charge: Optional[Charge] = None
        self._arm_spec: Optional[Tuple[str, int]] = None
        self._op_flag: Optional[str] = None
        self._memory_limit = LIMIT_POOL
        # The running operation's waits in the byte pool, every gate of it together (_begin_gates)
        self._wait_budget = WaitBudget()
        self._op_reads = False
        # The node's transaction's modes (begin's isolation, READ ONLY, DEFERRABLE), and whether nothing of the
        # node's has run in it yet, so a SET TRANSACTION may still set them (_set_transaction)
        self._tx_modes = TransactionModes()
        self._tx_fresh = False

    # ---- The gates ------------------------------------------------------------

    def _gate_of(self, dbapi: Any) -> Any:
        """The gate a DB-API connection goes through, or None (SQLite, a stand-in with none)."""
        return self._gates.get(id(dbapi)) if dbapi is not None else None

    def _gate_flag(self, dbapi: Any) -> Optional[str]:
        """
        The gate's flag of the last statement on a connection: None, ``over_cap`` or ``memory``.

        A ``memory`` flag also keeps the limit that held the rows
        (``_memory_limit``, :meth:`~.pg_gate.Gate.memory_limit`), which the
        refusal's words name.
        """
        gate = self._gate_of(dbapi)
        flag = gate.flagged() if gate is not None else None
        if flag == _FLAG_MEMORY:
            self._memory_limit = gate_limit(gate)
        return flag

    def _gate_flagged_count(self, dbapi: Any, rowcount: Any) -> int:
        """
        The rows a statement the gate flagged moved: its CommandComplete count, else the driver's ``rowcount``.

        After a flag the gate forwards one NULL row of the cycle and drops the
        rest, and psycopg2's ``rowcount`` for rows is the
        rows received (``PQntuples``), not the rows the statement moved; the
        gate reads the count from the statement's tag.

        Args:
            dbapi: The DB-API connection.
            rowcount: The driver's ``rowcount``, for a connection with no gate or a tag with no count.

        Returns:
            Rows, 0 or more.
        """
        gate = self._gate_of(dbapi)
        count = gate.flagged_count() if gate is not None else None
        if count is None:
            count = rowcount
        try:
            return max(0, int(count or 0))
        except (TypeError, ValueError):
            return 0

    def _gate_settle(self, dbapi: Any, parts: Optional['_Parts'] = None) -> None:
        """
        After a batch is consumed: the connection's reservation set down to what the operation actually holds.

        What it holds (:meth:`_held`): the reply bytes it keeps (:attr:`_kept`,
        0 for rows passed over), a chunked row's parts in progress
        (``parts``), and the door cursor's page being read
        (:attr:`_page_held`); the rest is given back, so a MOVE or the rows
        before a FETCH ABSOLUTE hold nothing between batches. Nothing for a
        connection with no gate; never raises.

        Args:
            dbapi: The DB-API connection.
            parts: The chunked row being joined on it, if any.
        """
        gate = self._gate_of(dbapi)
        if gate is None:
            return
        # The connection the operation's rows are counted at: the reply's bytes are handed over from it
        self._reply_dbapi = dbapi
        try:
            gate.settle(self._held(parts))
            # A row reserved whole at its first part and still arriving pays for its next parts from its reservation
            #: the room it holds beyond its buffer, so it never waits in line for its own parts
            prepay = getattr(gate, 'prepay', None)
            if prepay is not None:
                arriving = parts is not None and parts.open and self._row_held > 0
                prepay(max(0, self._row_held - parts.held) if arriving and parts is not None else 0)
        except Exception as exc:
            forget_frames(exc)
            _log.debug('database door: settling a gate failed (%s)', type(exc).__name__)

    def _held(self, parts: Optional['_Parts'] = None) -> int:
        """
        The bytes the running operation holds.

        Kept reply bytes and what their chunked rows cost beyond them, the
        rows charged at their first part and not yet placed, the cursor's
        page and its pending rows (each at its charge), and a chunked row's
        parts in progress when no charge covers them.

        Args:
            parts: The chunked row being joined, if any.

        Returns:
            Bytes.
        """
        parts_held = max(0, parts.held) if parts is not None and not self._row_held else 0
        return (
            max(0, self._kept)
            + max(0, self._kept_extra)
            + max(0, self._page_held)
            + max(0, self._pending_held)
            + max(0, self._row_held)
            + parts_held
        )

    def _row_hook(self, conn: Any, *, paging: bool, read_path: bool, in_transaction: bool) -> Callable[[int], None]:
        """
        What a chunked reader calls at a row's first part with the row's cost: reserved at the connection's gate.

        The wait is the pool's (its line, its ceiling, the operation's
        deadline). Past it the row is refused as a gate's memory flag is:
        the door's own cursor ends (``_Flagged``), any other read fails as
        the flagged statement would (:meth:`_flagged_failure`).

        Args:
            conn: The connection the rows come on.
            paging: The door's own cursor.
            read_path: The read paths' words for the refusal.
            in_transaction: Whether the door's transaction is open, for the refusal's words.
        """
        dbapi = _dbapi_of(conn)

        def charge(size: int) -> None:
            gate = self._gate_of(dbapi)
            reserve = getattr(gate, 'reserve', None)
            if gate is None or reserve is None:
                return
            self._reply_dbapi = dbapi
            if not reserve(size, self._deadline):
                self._memory_limit = gate_limit(gate)
                if paging:
                    raise _Flagged(_FLAG_MEMORY)
                raise self._flagged_failure(_FLAG_MEMORY, own_read=read_path, in_transaction=in_transaction)
            self._row_held += size

        return charge

    def _hand_reply(self, dbapi: Any, size: int, *, refuse: bool = True, refusal: str = 'reply') -> bool:
        """
        Move ``size`` of what a connection's gate holds to the reply's charge, counted until its frame is written.

        Nothing for no size or no gate. The bytes stay counted under the
        same org, person and owner (:meth:`~.pg_gate.Gate.hand_over`); what
        the operation took already (a cursor's page, before its connection
        closed) is joined with them. A connection that closed during the
        operation still hands its rows over from its gate, kept aside until
        the operation's end (:meth:`_close_gate`).

        Never with less counted than ``size``: rows the gate
        reserved less for than the door keeps of them (a small row's JSON
        escaped to six times its wire bytes, which the gate reserved at
        three) are topped up first, through the pool, beside a cursor's
        pending rows, which stay on the gate: waiting in line within the
        operation's budget (``Gate.reserve``), or, from a gate that ended,
        at once (:meth:`~.charge.Charge.grow`). Past that, the reply is
        refused in the words of the limit that held it, never handed over
        short. Beside a cursor's pending rows a top-up that fails refuses the
        reply before anything moves: what the gate holds is theirs too, and
        a hand-over from it would leave them counted short.

        Args:
            dbapi: The DB-API connection whose gate counted the rows.
            size: Bytes.
            refuse: Raise the refusal; False: answer False instead (a failure's own path, which then keeps none
                of the rows).
            refusal: The refusal's words (:data:`_MEMORY_REFUSALS`): ``reply`` for a read, ``cursor`` for a door
                cursor's page, ``reply_ran`` for a statement that ran.

        Returns:
            True when the reply's bytes are all counted (or there is nothing to count them on).

        Raises:
            DoorMemoryFailure: ``refuse``, and the pool could not take the rest.
        """
        if size <= 0 or dbapi is None:
            return True
        gate = self._gate_of(dbapi) or self._closed_gates.get(id(dbapi))
        if gate is None:
            return True
        # Step 1: what the reply keeps beyond what the gate holds, reserved first within the operation's budget
        held = getattr(gate, 'held', None)
        short = size + max(0, self._pending_held) - held if isinstance(held, int) else 0
        if short > 0:
            try:
                reserved = bool(gate.reserve(short, self._deadline))
            except Exception as exc:
                forget_frames(exc)
                _log.debug('database door: topping up a reply failed (%s)', type(exc).__name__)
                reserved = False
            if not reserved:
                self._memory_limit = gate_limit(gate)
                if self._pending_held > 0:
                    # A cursor's pending rows stay on the gate: handing the reply what the gate holds would leave
                    # them counted short of what they hold until the cursor's next fetch, so the reply is refused
                    # here, before a byte of the gate's moves
                    if refuse:
                        raise _memory_failure(refusal, self._memory_limit)
                    return False
        # Step 2: moved to the reply's charge; from a gate that ended (it can take no more), the rest at once
        try:
            charge = gate.hand_over(size)
        except Exception as exc:
            forget_frames(exc)
            _log.debug('database door: handing a reply its bytes failed (%s)', type(exc).__name__)
            charge = None
        moved = getattr(charge, 'size', 0) if charge is not None else 0
        if charge is not None and isinstance(held, int) and moved < size:
            if charge.grow(size - moved):
                moved = size
            else:
                self._memory_limit = charge.limit(size - moved)
        if charge is not None:
            if self._reply_charge is None:
                self._reply_charge = charge
            else:
                self._reply_charge.absorb(charge)
        if moved >= size or not isinstance(held, int):
            return True
        if refuse:
            raise _memory_failure(refusal, self._memory_limit)
        return False

    def _gate_flagged_rows(self, dbapi: Any) -> int:
        """The rows the gate forwarded whole before its flag of the last statement on a connection (0 with no gate)."""
        gate = self._gate_of(dbapi)
        if gate is None:
            return 0
        try:
            return max(0, int(gate.flagged_rows()))
        except Exception as caught:
            forget_frames(caught)
            return 0

    def _arm_next(self, mode: str = 'keep', frames: int = 0) -> None:
        """
        How the next statement sent through SQLAlchemy is armed at its gate (:meth:`_on_pg_cursor` takes it once).

        Args:
            mode: ``keep``, or ``pass`` for a FETCH whose rows the door will not keep.
            frames: The reply bytes the statement's rows' framing stands for beside their values (:meth:`_arm`).
        """
        self._arm_spec = (mode, frames)

    def _arm(self, conn: Any, mode: str = 'keep', frames: int = 0) -> None:
        """
        Arm a connection's gate for the statement about to be sent: the reply bytes left, the mode, the deadline.

        The reply bytes left are :data:`MAX_RESULT_BYTES` less what the
        operation keeps so far (:attr:`_kept`), and ``frames``: the bytes
        the rows' wire framing stands for, so the gate (which charges wire
        bytes against 1.5 times the reply bytes) never cuts a row the
        reply's own check would take; the reply's own check still decides,
        as before.

        A gate that died (its upstream closed, its loop died: perhaps while
        the handle was idle) answers ``lost`` before anything is sent on it,
        once: the gate is closed and let go, and the SQLAlchemy connection
        over it is invalidated, so the next call opens a new connection with
        a gate of its own. A transaction open on the
        handle ended with the connection.

        Args:
            conn: The SQLAlchemy connection the statement goes on.
            mode: ``keep``, or ``pass`` for a FETCH whose rows the door will not keep.
            frames: The reply bytes the statement's rows' framing stands for.

        Raises:
            DoorQueryFailure: ``lost``: the connection's gate is gone.
        """
        dbapi = _dbapi_of(conn)
        gate = self._gate_of(dbapi)
        if gate is None:
            return
        if not gate.alive:
            self._close_gate(dbapi)
            invalidate = getattr(conn, 'invalidate', None)
            if invalidate is not None:
                try:
                    invalidate()
                except Exception as exc:
                    forget_frames(exc)
                    _log.debug(
                        'database door: invalidating a connection whose gate died failed (%s)', type(exc).__name__
                    )
            raise DoorQueryFailure(KIND_LOST, _GATE_GONE)
        gate.arm(max(0, MAX_RESULT_BYTES - self._kept) + max(0, frames), mode=mode, deadline=self._deadline)

    def _gates_default(self, deadline: Optional[float]) -> None:
        """Every gate's waits for a statement the door does not arm end at ``deadline`` (None: the gate's own)."""
        with self._cancel_lock:
            gates = list(self._gates.values())
        for gate in gates:
            try:
                gate.arm_default(None, deadline=deadline)
            except Exception as exc:
                forget_frames(exc)
                _log.debug('database door: setting a gate default failed (%s)', type(exc).__name__)

    def _begin_gates(self) -> None:
        """
        At an operation's start: every gate's pool waits from here share the operation's one budget (rule 3); never raises.

        The operation is the door's call (:meth:`call`), which owns one
        :class:`~.memory.WaitBudget`: every statement and FETCH it
        sends, on the handle's connection and its cursors' (one opened during
        the operation too, :meth:`_connect_gated`), and the door's own
        reservation of each chunked row (:meth:`_row_hook`), wait at most
        ``RR_DOORS_POOL_WAIT`` seconds in all.
        """
        self._wait_budget = WaitBudget()
        with self._cancel_lock:
            gates = list(self._gates.values())
        for gate in gates:
            self._begin_gate(gate)

    def _begin_gate(self, gate: Any) -> None:
        """One gate's waits from here on the running operation's budget (``Gate.begin_operation``); never raises."""
        begin = getattr(gate, 'begin_operation', None)
        if begin is None:
            return
        try:
            begin(self._wait_budget)
        except Exception as exc:
            forget_frames(exc)
            _log.debug('database door: starting a gate operation failed (%s)', type(exc).__name__)

    def _pool_wait_limit(self, seconds: float) -> Optional[str]:
        """
        The limit that held the running operation's waits in the byte pool when they took its timeout (rule 3), else None.

        They took it when they took at least half of ``seconds``, the time
        the statement had (:func:`~.memory.waits_took_timeout`); a
        shorter wait leaves the statement's own timeout words. Read from the
        operation's budget, and across its gates, those that closed during it
        too (a cursor's, closed with it): the longest names it.

        Args:
            seconds: The statement's timeout.
        """
        budget = getattr(self, '_wait_budget', None)
        longest, limit = (budget.waited, budget.limit) if budget is not None else (0.0, None)
        with self._cancel_lock:
            gates = list(self._gates.values()) + list(self._closed_gates.values())
        for gate in gates:
            waited = gate_waited(gate)
            if waited > longest:
                longest, limit = waited, gate_wait_limit(gate)
        if not waits_took_timeout(longest, seconds):
            return None
        return limit or LIMIT_POOL

    def _waited(self, failure: DoorQueryFailure) -> DoorQueryFailure:
        """
        A statement's timeout in its ordinary words, told as the memory refusal it is when the operation waited (rule 3).

        Only the timeout's own words are reworded (:func:`_timeout_words`, and
        :func:`_aborted_by_timeout` inside the node's transaction), for the
        operation's timeout (:attr:`_timeout`); its kind stays. An operation
        whose waits in the byte pool's line took less than half that time
        keeps them exactly (:func:`~.memory.waits_took_timeout`):
        it was slow, not starved.

        Args:
            failure: The operation's failure.

        Returns:
            ``failure`` itself, or a memory refusal of the same kind in :func:`_waited_words`.
        """
        if isinstance(failure, DoorMemoryFailure):
            return failure
        seconds, ceiling = self._timeout
        words = str(failure)
        if failure.kind == KIND_TIMEOUT and words == _timeout_words(seconds, ceiling):
            refusal = 'unknown' if self._commit_sent else 'timeout'
        elif failure.kind == KIND_ABORTED and words == _aborted_by_timeout(seconds, ceiling):
            refusal = 'aborted'
        else:
            return failure
        limit = self._pool_wait_limit(seconds)
        if limit is None:
            return failure
        return DoorMemoryFailure(failure.kind, _waited_words(refusal, limit, seconds, ceiling))

    def _release_gates(self) -> None:
        """
        At an operation's end: every gate gives back what the operation reserved in the byte pool; never raises.

        But an open cursor's pending rows: its gate keeps what they
        hold (:attr:`_Cursor.held`) until a fetch takes them or the cursor
        closes. The reply's bytes were handed over before (:meth:`_hand_reply`).
        """
        with self._cancel_lock:
            gates = list(self._gates.items())
        stays = {id(_dbapi_of(cursor.conn)): cursor.held for cursor in list(self._cursors.values()) if cursor.held}
        for key, gate in gates:
            try:
                stay = stays.get(key, 0)
                if stay:
                    gate.settle(stay)
                else:
                    gate.release()
            except Exception as exc:
                forget_frames(exc)
                _log.debug('database door: releasing a gate failed (%s)', type(exc).__name__)

    def _flagged_failure(
        self, flag: str, *, own_read: bool, in_transaction: bool, moved: bool = True
    ) -> DoorQueryFailure:
        """
        What a statement the gate cut answers: its rows came NULL, and none of them is ever read as a row.

        ``over_cap``: past the reply's cap, in today's words for it
        (``overflow``). ``memory``: the byte pool could not take its rows
        within its wait's bound (``RR_DOORS_POOL_WAIT``, or the deadline
        first), answered exactly for where the node stands, as
        a memory refusal (class ``memory``, :data:`_MEMORY_REFUSALS`) whose
        words name the limit that held it (``_memory_limit``, the gate's):

        - a unit whose COMMIT was already sent: whether the commit was
          applied is not known (``timeout``, ``unknown``'s words), never
          "rolled back";
        - nothing the node can see changed: ``busy``, try again. The door's
          own read; or a statement outside the node's transaction (its unit
          is rolled back) no row of which had moved before the wait
          (``moved`` False);
        - inside the node's transaction: what the statement did stays in it,
          so ``aborted`` (roll back, begin again), and the handle counts the
          transaction aborted as a timeout leaves it (only a rollback
          ends it);
        - otherwise (a unit whose rows had begun to move): ``timeout``, its
          unit rolled back, nothing committed.

        Args:
            flag: The gate's flag.
            own_read: The door's own read (nothing it runs changes data).
            in_transaction: The statement ran inside the node's transaction.
            moved: Rows of the statement had moved before the wait ended
                (:meth:`Gate.flagged_rows`, or an earlier FETCH of it); True
                where it cannot be told.
        """
        if flag != _FLAG_MEMORY:
            return _too_many_bytes()
        if self._commit_sent:
            return _memory_failure('unknown', self._memory_limit)
        if own_read or (not moved and not in_transaction):
            return _memory_failure('busy', self._memory_limit)
        if in_transaction:
            self._aborted = True
            return _memory_failure('aborted', self._memory_limit)
        return _memory_failure('timeout', self._memory_limit)

    def _refuse_flagged(self, conn: Connection, *, own_read: bool, in_transaction: bool) -> None:
        """
        Right after a statement returned, before any row of it is read: refuse it if its gate cut it.

        Raises:
            DoorQueryFailure: :meth:`_flagged_failure`'s.
        """
        dbapi = _dbapi_of(conn)
        flag = self._gate_flag(dbapi)
        if flag is not None:
            self._op_flag = None
            moved = self._gate_flagged_rows(dbapi) > 0
            raise self._flagged_failure(flag, own_read=own_read, in_transaction=in_transaction, moved=moved)

    def _refuse_unseen_flag(self) -> None:
        """
        The net: a statement of the operation its gate cut that no reader looked at fails it (never answered whole).

        Where its rows stood is not known here, so it is never answered
        ``busy`` unless it was the door's own read (:meth:`_flagged_failure`).

        Raises:
            DoorQueryFailure: :meth:`_flagged_failure`'s, for the operation's kind and the handle's transaction.
        """
        flag, self._op_flag = self._op_flag, None
        if flag is not None:
            raise self._flagged_failure(flag, own_read=self._op_reads, in_transaction=self._pc.in_transaction)

    def _collect(self, result: Any, row_mode: str, max_rows: int, conn: Any = None) -> Dict[str, Any]:
        """
        Read a result within both caps, each row checked as it arrives: at most ``max_rows + 1`` rows, and the bytes.

        Rows come from the driver in batches :meth:`_batch` sizes (one at a
        time on SQLite), so no more than the caps allow is ever held. A
        PostgreSQL row is written as the reply's JSON as it is read
        (:meth:`_Rows.encode`) and kept as those bytes. The result is
        closed before this returns or raises: a server-side cursor's CLOSE
        runs inside its transaction. Once it is closed (its rows freed in
        the driver), the connection's gate sets its reservation down to what
        the operation keeps (:meth:`_gate_settle`).

        Args:
            result: The SQLAlchemy result.
            row_mode: ``'object'`` or ``'array'``.
            max_rows: The most rows the result may hold.
            conn: The connection the result came on, for its gate's settle; None settles nothing.

        Returns:
            ``{columns, rows, affectedRows}``.

        Raises:
            DoorQueryFailure: ``overflow``, raised inside the caller's unit, which rolls it back.
        """
        # Step 1: a statement without rows reports what it changed; drivers that cannot tell report -1
        if not result.returns_rows:
            count = result.rowcount
            return {'columns': [], 'rows': [], 'affectedRows': count if isinstance(count, int) and count >= 0 else 0}
        # Step 2: the rows as they arrive, one past the row cap at most, each within the byte cap
        columns = list(result.keys())
        entries = _entry_bytes(columns)
        # A node's FETCH carries its rows written and sized already (_keep): they are never written again
        preshaped = getattr(result, 'shaped', False) is True
        encode = getattr(result, 'encode', None)
        rows: List[Any] = []
        size = largest = 0
        try:
            # A chunk-guarded result (a read's query) is fetched as the door's cursor fetches: rows on the wire,
            # within one FETCH's wire bytes and the session's work_mem, its large rows joined from their parts
            chunked = getattr(result, 'chunked', False) is True
            while True:
                if chunked:
                    want = self._page_batch(max_rows + 1 - len(rows), result)
                else:
                    want = self._batch(max_rows + 1 - len(rows), size, largest, len(rows))
                    # Its result kept under the session's work_mem as well, at the largest row seen
                    sizes = getattr(result, 'sizes', None)
                    if sizes is not None and sizes.work_mem and largest:
                        want = max(1, min(want, sizes.rows_for(largest)))
                batch = result.fetchmany(want)
                # By index, so nothing (enumerate's reused tuple) keeps a row once it is let go
                for index in range(len(batch)):
                    raw = batch[index]
                    batch[index] = None
                    if len(rows) >= max_rows:
                        raise _too_many_rows(max_rows)
                    # Its cost, reserved at its first part (a chunked row's), and what shaping it added:
                    # kept with the row, beside its bytes
                    charged = raw if raw.__class__ is _Charged else None
                    # The values past the room left (the guard's flag, the reply's JSON as it is written): refused
                    # as they are reached; otherwise written and sized in one pass
                    if preshaped:
                        shaped = raw
                    elif raw is _OVER_CAP:
                        shaped = None
                    elif encode is not None:
                        shaped = encode(raw, MAX_RESULT_BYTES - size)
                    else:
                        shaped = _shaped(raw, MAX_RESULT_BYTES - size)
                    # The row is let go as soon as it is written, and before a refusal, so nothing keeps it
                    raw = None
                    charge = charged.charge if charged is not None else 0
                    charged = None
                    self._row_held = max(0, self._row_held - charge)
                    if shaped is None:
                        batch.clear()
                        raise _too_many_bytes()
                    values, row_size = shaped
                    shaped = None
                    row, row_size = _as_row(values, row_size, columns, entries, row_mode)
                    values = None
                    size += row_size
                    largest = max(largest, row_size)
                    if size > MAX_RESULT_BYTES:
                        batch.clear()
                        raise _too_many_bytes()
                    rows.append(row)
                    row = None
                    self._kept = size
                    self._kept_extra += max(0, charge - row_size)
                # A chunked result ends when a FETCH came back short (its rows are logical: a large one is many on
                # the wire)
                if result.ended if chunked else len(batch) < want:
                    break
        finally:
            _close_result(result)
            if conn is not None:
                self._gate_settle(_dbapi_of(conn))
        return {'columns': columns, 'rows': _reply_rows(rows), 'affectedRows': 0}

    def _params_arg(self, args: Dict[str, Any]) -> Optional[List[Any]]:
        """
        ``params``: None, or an array of values for ``$1..$n``, read from the wire and bound as the dialect takes them.

        An object (a dict), at the top or inside a list, is refused in words
        naming its placeholder: no driver binds one (on
        develop psycopg2 refused it with "can't adapt type 'dict'", sqlite3
        with "type 'dict' is not supported"), and the node's JSON goes as text
        (``$1::jsonb`` with the object written as a JSON string), as the
        insert lanes write theirs.

        Raises:
            ValueError: ``params`` is no array, or holds an object.
        """
        params = args.get('params')
        if params is None:
            return None
        if not isinstance(params, list):
            raise ValueError('"params" must be an array of values for $1..$n')
        values = decode_params(params)
        for index, value in enumerate(values, start=1):
            if _holds_object(value):
                raise ValueError(
                    f'"params" ${index} is an object, and the database door binds no object (no driver does): send '
                    f'it as JSON text, ${index}::jsonb with the object written as a JSON string.'
                )
        return [_sqlite_bind(value) for value in values] if self.dialect == 'sqlite' else values

    def _settle(self) -> None:
        """
        After an operation: a transaction that ended gives its slot back, its DDL drops the cached schema, and its
        cursors are forgotten, WITH HOLD ones too: PostgreSQL closed the others with it, and the door closes a held
        one before its COMMIT or at the start of the next unit (:data:`SESSION_CLEAR`).
        """
        if self._pc.in_transaction:
            return
        self._tx_modes, self._tx_fresh = TransactionModes(), False
        if self._holds_slot:
            self._holds_slot = False
            _give_slot(self._slot_key)
        if self._ddl_in_transaction:
            self._ddl_in_transaction = False
            _schema_drop(self._key)
        self._node_cursors.clear()

    # ---- Engine events --------------------------------------------------------

    def _on_sqlite_connect(self, dbapi_connection: Any, connection_record: Any) -> None:
        """
        Set up a new SQLite connection: the OSS pragmas (§7.7), the guard, SQLAlchemy's transactions, the deadline.

        It runs for every connection of the engine: the handle's and each
        cursor's alike.

        Args:
            dbapi_connection: The sqlite3 connection.
            connection_record: SQLAlchemy's record of it; not used.
        """
        # Step 1: no implicit BEGIN or COMMIT from the driver: _sqlite_begin sends the BEGIN
        dbapi_connection.isolation_level = None
        # Step 2: WAL, a 5 s wait on a locked database, foreign keys enforced. A probe changes nothing of the
        # file: its journal mode stays as it is
        cursor = dbapi_connection.cursor()
        try:
            if not self._probe:
                cursor.execute('PRAGMA journal_mode=WAL')
            cursor.execute('PRAGMA busy_timeout=5000')
            cursor.execute('PRAGMA foreign_keys=ON')
        finally:
            cursor.close()
        # Step 3: after the door's own pragmas, the connection is confined to its file: no ATTACH, no DETACH (nor
        # VACUUM INTO), and only the allowed pragmas
        sqlite_guard.guard(dbapi_connection)
        # Step 4: the statement deadline, looked at every few thousand VM steps
        dbapi_connection.set_progress_handler(self._on_sqlite_progress, _PROGRESS_STEPS)

    def _on_pg_connect(self, dbapi_connection: Any, connection_record: Any) -> None:
        """
        A new PostgreSQL connection: refused unless its session reads '...' with backslash literal (a quoting mismatch otherwise).

        Its server_version_num is kept (no round trip: psycopg2 holds it from
        the connect), and, the first time this process meets the target's
        server at 14 or later, whether it takes the client check is probed
        (:func:`_probe_client_check`).
        """
        _require_conforming_strings(dbapi_connection)
        version = _server_version(dbapi_connection)
        # Kept for the connections still open only (the handle's and its cursors', _on_connect_known's list)
        with self._cancel_lock:
            live = {id(dbapi) for dbapi in self._live if not _dbapi_closed(dbapi)}
        self._server_versions = {key: value for key, value in self._server_versions.items() if key in live}
        self._server_versions[id(dbapi_connection)] = version
        # The pooler-tracked settings the connection opened with: what every unit's reset sets back
        values = getattr(self, '_session_values', {})
        self._session_values = {key: value for key, value in values.items() if key in live}
        self._session_values[id(dbapi_connection)] = _opening_values(dbapi_connection)
        if version >= _CLIENT_CHECK_SINCE:
            with _client_check_lock:
                known = self._key in _client_check_taken
            if not known:
                taken = _probe_client_check(dbapi_connection)
                if taken is not None:
                    with _client_check_lock:
                        _client_check_taken[self._key] = taken

    def _session_reset(self, conn: Connection, modes: Optional[TransactionModes] = None) -> str:
        """
        The session reset for one of this handle's connections (:func:`_pg_session_reset`).

        The pooler-tracked settings are set back to the values the connection
        opened with (read at its connect, :meth:`_on_pg_connect`), so each
        unit starts with the door's values, whatever a node's session SET
        left: no database node on develop carried a session TimeZone or
        application_name from one call to the next.

        Args:
            conn: The connection the opening goes on.
            modes: The node's transaction modes (begin's); None for the door's own READ COMMITTED.

        Returns:
            The ``;``-chain.
        """
        try:
            dbapi = conn.connection.dbapi_connection
        except Exception as caught:
            forget_frames(caught)
            dbapi = None
        values = getattr(self, '_session_values', {}).get(id(dbapi)) if dbapi is not None else None
        return _pg_session_reset(conn, values, modes)

    def _pg_version(self, conn: Connection) -> int:
        """The server_version_num of ``conn``'s server, as psycopg2 holds it from the connect; 0 when not known."""
        try:
            return _server_version(_dbapi_of(conn))
        except Exception:  # noqa: BLE001 - not known: the pins take the form that needs no version
            return 0

    def _checks_client(self, conn: Connection) -> bool:
        """
        Whether the door's transactions on ``conn`` set the client check (:data:`CLIENT_CHECK_INTERVAL`).

        PostgreSQL only, on a connection whose server is 14 or later
        (``server_version_num``, read once a connection, :meth:`_on_pg_connect`)
        and whose target's server took the probe's value: elsewhere nothing
        is set, and the orphaned-statement case stands as stated there.
        """
        if self.dialect != 'postgresql':
            return False
        try:
            dbapi = conn.connection.dbapi_connection
        except Exception as caught:
            forget_frames(caught)
            return False
        if self._server_versions.get(id(dbapi), 0) < _CLIENT_CHECK_SINCE:
            return False
        with _client_check_lock:
            return _client_check_taken.get(self._key, False)

    def _on_pg_checkout(self, dbapi_connection: Any, connection_record: Any, connection_proxy: Any) -> None:
        """Each use of a PostgreSQL connection: the same check, so a RESET or DISCARD that reached it is caught."""
        _require_conforming_strings(dbapi_connection)

    def _on_pg_cursor(
        self, conn: Any, cursor: Any, statement: Any, parameters: Any, context: Any, executemany: bool
    ) -> None:
        """
        Before a statement runs on PostgreSQL: a node statement's cursor reads raw text; every one is armed.

        Raw text: every type psycopg2 converts, the global typecasters' and
        the connection's own (uuid, uuid[] and hstore, which SQLAlchemy
        registers on each connection; :func:`_raw_oids`), so the door writes
        each value's JSON from its text (:class:`_Plan`). Only a cursor whose
        statement carries :data:`_RAW_TEXT_OPTION` (the door's node
        statements): the door's own statements, the schema's reflection and
        R10's keep psycopg2's conversions. The arm: what the door set for
        this statement (:meth:`_arm_next`), else the reply bytes left and one
        row's framing, ``keep`` (:meth:`_arm`).
        """
        options = getattr(context, 'execution_options', None) or {}
        if options.get('rr_raw_text'):
            import psycopg2.extensions as extensions

            extensions.register_type(_raw_text_type(_connection_casters(cursor)), cursor)
        # Every statement that goes through SQLAlchemy is armed at its connection's gate, the door's own and R10's
        # included: with what the door set for it (:meth:`_arm_next`), else the cap left and one row's framing
        spec, self._arm_spec = self._arm_spec, None
        self._arm(conn, *(spec or ('keep', _framed(_ROW_FRAMES_MAX))))

    def _on_pg_executed(
        self, conn: Any, cursor: Any, statement: Any, parameters: Any, context: Any, executemany: bool
    ) -> None:
        """After a statement returned: the gate's flag of it, kept for the operation's net (:meth:`call`)."""
        flag = self._gate_flag(_dbapi_of(conn))
        if flag is not None:
            self._op_flag = flag

    def _on_pg_close(self, dbapi_connection: Any, connection_record: Any) -> None:
        """A PostgreSQL connection closed: its gate closes too (both sides), and is let go."""
        self._close_gate(dbapi_connection)

    def _on_pg_close_detached(self, dbapi_connection: Any) -> None:
        """A detached PostgreSQL connection closed: its gate closes too."""
        self._close_gate(dbapi_connection)

    def _pooler_was_full(self) -> bool:
        """
        Whether a connection of this operation waited in the pooler until its query_wait_timeout ended it.

        Read from the gates still held and from one let go during the
        operation (:meth:`_close_gate`): the error PgBouncer sends comes
        through the gate, while libpq reports only the closed connection.

        Returns:
            True when the pooler ended a wait (``pg_gate.POOLER_WAIT_ENDED``).
        """
        if getattr(self, '_pooler_full', False):
            return True
        with self._cancel_lock:
            gates = list(self._gates.values())
        return any(getattr(gate, 'pooler_wait_ended', lambda: False)() for gate in gates)

    def _close_gate(self, dbapi_connection: Any) -> None:
        """
        Close and forget a connection's gate; never raises.

        A connection that closes while an operation runs (a read's reset that
        failed discards it, after its rows were read) may still owe those rows
        to the operation's reply: its gate is kept aside, found by
        :meth:`_hand_reply`, and closed at the operation's end.
        """
        held = False
        with self._cancel_lock:
            gate = self._gates.pop(id(dbapi_connection), None)
            if gate is not None and self._running:
                self._closed_gates[id(dbapi_connection)] = gate
                held = True
        if gate is not None:
            # The pooler ended this connection's wait for a server connection: the operation answers busy (_POOLER_FULL)
            if getattr(gate, 'pooler_wait_ended', lambda: False)():
                self._pooler_full = True
            if not held:
                self._close_gates([gate])

    @staticmethod
    def _close_gates(gates: List[Any]) -> None:
        """Close gates, each giving back everything it holds; never raises."""
        for gate in gates:
            try:
                gate.close()
            except Exception as exc:
                forget_frames(exc)
                _log.debug('database door: closing a gate failed (%s)', type(exc).__name__)

    def _on_do_connect(self, dialect: Any, connection_record: Any, cargs: Any, cparams: Any) -> Any:
        """
        Open a DB-API connection; a failure leaves as :class:`DoorConnectFailure` in a fixed sentence.

        The driver's connect text names the host, its address, the port, the
        role and the database: it never reaches a log line or a reply. The
        listener drops the target's cached DSN on this failure.

        PostgreSQL: through a gate of its own (:func:`~.pg_gate.open_gate`):
        the gate logs in to the target with its DSN, and libpq connects to the
        gate on loopback with the gate's parameters and the door's own
        (``connect_timeout``, ``client_encoding``, ``options``). The gate is
        kept with the connection (:meth:`_gate_of`) for each statement's arm,
        its flag, the operation's release, a cancel and the close. A gate
        that cannot open (a refused DSN parameter, no listener) is the same
        fixed sentence; its own words name a parameter at most, never a host,
        and go to the log.

        A probe's SQLite file is opened by :func:`~.backend.sqlite_probe_uri`
        (``mode=rw``), which never creates it: a file removed after the
        probe's resolver saw it stays removed.

        Args:
            dialect: SQLAlchemy's dialect, whose ``connect`` opens the connection.
            connection_record: SQLAlchemy's record of it; not used.
            cargs: The connect's positional arguments.
            cparams: Its keyword arguments.

        Returns:
            The connection.

        Raises:
            DoorConnectFailure: The connect or the login failed.
            DoorTargetMissing: A probe's SQLite file is not there.
        """
        if self.dialect == 'postgresql':
            return self._connect_gated(dialect, cparams)
        path = None
        if self._probe:
            path = cargs[0]
            cargs = [sqlite_probe_uri(path), *cargs[1:]]
            cparams = {**cparams, 'uri': True}
        try:
            return dialect.connect(*cargs, **cparams)
        except Exception as exc:
            if path is not None and not os.path.exists(path):
                raise DoorTargetMissing() from None
            _log.warning('database door: cannot connect to target %s (%s)', self._key, type(exc).__name__)
            raise DoorConnectFailure(_CONNECT_FAILED) from None

    def _connect_gated(self, dialect: Any, cparams: Dict[str, Any]) -> Any:
        """
        A PostgreSQL connection through a gate of its own: the gate opened, then libpq connected to it.

        Raises:
            DoorConnectFailure: The gate could not open, or libpq could not connect through it (fixed sentence).
        """
        # Step 1: the gate, its reservations counted under the target's org
        try:
            from .pg_gate import open_gate

            gate = open_gate(
                self._dsn,
                connect_timeout=_CONNECT_TIMEOUT,
                party=self._party,
                person=self._person,
                owner=self._owner,
            )
        except DoorConnectFailure as exc:
            # The gate's words name a DSN parameter at most (never its value, a host or the DSN): the operator's
            _log.warning('database door: no gate to target %s: %s', self._key, exc)
            raise DoorConnectFailure(_CONNECT_FAILED) from None
        except Exception as exc:
            _log.warning('database door: no gate to target %s (%s)', self._key, type(exc).__name__)
            raise DoorConnectFailure(_CONNECT_FAILED) from None
        # Step 2: libpq to the gate, with the door's own connect parameters (the target's go to the gate alone)
        params: Dict[str, Any] = dict(gate.libpq_params())
        seconds = getattr(gate, 'connect_seconds', _CONNECT_TIMEOUT) or _CONNECT_TIMEOUT
        params['connect_timeout'] = max(_CONNECT_TIMEOUT, int(math.ceil(seconds)))
        for name in ('client_encoding', 'options'):
            if name in cparams:
                params[name] = cparams[name]
        try:
            dbapi = dialect.connect(**params)
        except Exception as exc:
            gate.close()
            _log.warning('database door: cannot connect to target %s (%s)', self._key, type(exc).__name__)
            raise DoorConnectFailure(_CONNECT_FAILED) from None
        # Step 3: kept with the connection
        if self._deadline is not None:
            gate.arm_default(None, deadline=self._deadline)
        with self._cancel_lock:
            # A closed connection's gate still kept under an identity Python gave the new one goes closed
            stale = self._gates.get(id(dbapi))
            self._gates[id(dbapi)] = gate
            running = self._running
        # A connection opened mid-operation (a cursor's) waits on the operation's own budget
        if running:
            self._begin_gate(gate)
        if stale is not None and stale is not gate:
            try:
                stale.close()
            except Exception as exc:
                forget_frames(exc)
                _log.debug('database door: closing a gate failed (%s)', type(exc).__name__)
        return dbapi

    def _on_sqlite_progress(self) -> int:
        """SQLite's progress handler: interrupt the running statement past the operation's deadline, or once cancelled."""
        deadline = self._deadline
        # Only inside a deadline's block: a unit's rollback after it, and the handle's close, are never cut short
        if self._cancelled and deadline is not None:
            self._interrupted = True
            return 1
        if deadline is not None and time.monotonic() > deadline:
            self._interrupted = True
            return 1
        return 0

    def _on_connect_known(self, dbapi_connection: Any, connection_record: Any) -> None:
        """
        Every new PostgreSQL DB-API connection of the engine, kept for :meth:`cancel`; closed ones are let go here.

        SQLite keeps none: its cancel is the progress handler's flag alone, and
        nothing may call into a SQLite connection from another thread while a
        statement runs on it.
        """
        if self.dialect != 'postgresql':
            return
        with self._cancel_lock:
            self._live = [dbapi for dbapi in self._live if not _dbapi_closed(dbapi)]
            self._live.append(dbapi_connection)
            live = {id(dbapi) for dbapi in self._live}
            dropped = [gate for key, gate in self._gates.items() if key not in live]
            self._gates = {key: gate for key, gate in self._gates.items() if key in live}
        # A gate let go here is closed, never just forgotten: its close gives back all it holds
        for gate in dropped:
            try:
                gate.close()
            except Exception as exc:
                forget_frames(exc)
                _log.debug('database door: closing a gate failed (%s)', type(exc).__name__)


# ==== Arguments ===============================================================


def _sql_arg(args: Dict[str, Any]) -> str:
    """``sql``: a non-empty string."""
    sql = args.get('sql')
    if not isinstance(sql, str) or not sql.strip():
        raise ValueError('"sql" must be a non-empty string')
    return sql


def _row_mode_arg(args: Dict[str, Any]) -> str:
    """``rowMode``: ``'object'`` (the default) or ``'array'``."""
    row_mode = args.get('rowMode', 'object')
    if row_mode is None:
        return 'object'
    if row_mode not in ('object', 'array'):
        raise ValueError("\"rowMode\" must be 'object' or 'array'")
    return row_mode


def _max_rows_arg(args: Dict[str, Any], default: int) -> int:
    """
    ``maxRows``: a positive whole number, at most :data:`MAX_ROWS`.

    Above the cap it is the overflow interface §1.4 names, answered before
    anything runs (as the vector and graph doors answer it); not a positive
    whole number, it is a malformed argument.
    """
    max_rows = args.get('maxRows')
    if max_rows is None:
        return default
    if isinstance(max_rows, bool) or not isinstance(max_rows, int) or max_rows < 1:
        raise ValueError('"maxRows" must be a positive whole number')
    if max_rows > MAX_ROWS:
        raise DoorQueryFailure(KIND_OVERFLOW, f'"maxRows" is {max_rows}; a result may hold at most {MAX_ROWS} rows.')
    return max_rows


def _timeout_arg(args: Dict[str, Any], default: float, ceiling: Optional[float]) -> float:
    """
    ``timeout``: seconds above 0; a longer one is held to ``ceiling``, where there is one.

    The ceiling is :data:`~ai.egress.doors.backend.WRITE_DEADLINE` for an
    ``execute`` (None: the node's own timeout, held to nothing of the
    door's) and :data:`MAX_TIMEOUT` for a
    ``read``; a statement cancelled at it is told so in words naming both
    (:func:`_timeout_words`).
    """
    timeout = args.get('timeout')
    if timeout is None:
        return default if ceiling is None else min(default, ceiling)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not timeout > 0:
        raise ValueError('"timeout" must be a number of seconds above 0')
    # A whole number past what a float holds (10**400 is valid JSON) is a refusal, never an OverflowError
    try:
        seconds = float(timeout)
    except OverflowError:
        raise ValueError('"timeout" must be a number of seconds above 0 that a float can hold') from None
    if ceiling is not None:
        return min(seconds, ceiling)
    # No ceiling (a write, WRITE_DEADLINE None): the node's own, which must be a deadline at all
    if math.isinf(seconds):
        raise ValueError('"timeout" must be a finite number of seconds above 0')
    return seconds


def _flag_arg(args: Dict[str, Any], name: str) -> bool:
    """A true/false argument (``generated``, ``refresh``); absent is false."""
    value = args.get(name, False)
    if value is None:
        return False
    if not isinstance(value, bool):
        raise ValueError(f'"{name}" must be true or false')
    return value


def _modes_arg(args: Dict[str, Any]) -> TransactionModes:
    """
    The modes begin names: ``isolation``, ``readOnly`` and ``deferrable``, each optional.

    Args:
        args: The call's arguments.

    Returns:
        The modes named; none when none is.

    Raises:
        ValueError: An isolation level PostgreSQL has not, or a flag that is not true or false.
    """
    flags = {}
    for name in ('readOnly', 'deferrable'):
        value = args.get(name)
        if value is not None and not isinstance(value, bool):
            raise ValueError(f'"{name}" must be true or false')
        flags[name] = value
    return TransactionModes(isolation_level(args.get('isolation')), flags['readOnly'], flags['deferrable'])


def _tables_arg(args: Dict[str, Any]) -> Optional[List[str]]:
    """``tables``: None for every table, or an array of table names."""
    tables = args.get('tables')
    if tables is None:
        return None
    if not isinstance(tables, list) or not all(isinstance(name, str) for name in tables):
        raise ValueError('"tables" must be an array of table names')
    return tables


__all__ = [
    'CLIENT_CHECK_INTERVAL',
    'COMMIT_TIMEOUT',
    'DEFAULT_EXECUTE_ROWS',
    'DEFAULT_EXECUTE_TIMEOUT',
    'DEFAULT_READ_ROWS',
    'DEFAULT_READ_TIMEOUT',
    'EXPLAIN_TIMEOUT',
    'FETCH_ROW_THRESHOLD',
    'MAX_OPEN_TRANSACTIONS',
    'SCHEMA_CACHE_BYTES',
    'SCHEMA_ENTRY_BYTES',
    'SCHEMA_TIMEOUT',
    'SCHEMA_TOTAL_SECONDS',
    'SCHEMA_TTL',
    'BATCH_WIRE_BYTES',
    'CASTER_TEXT_MAX',
    'DatabaseBackend',
    'take_transaction_slot',
]
