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
The graph door's backend: Postgres with Apache AGE (R7, plan Appendix K §7.1, §7.6, §7.7).

One :class:`GraphBackend` per handle holds one psycopg2 connection to the
handle's target. Its operations are what ``rocketride_graph`` ran on its
IGlobal before R7, moved here unchanged in what they send:

* Cypher reaches AGE only through the translation layer
  (:mod:`ai.common.graph.age`), imported, never copied. A read-only query is
  translated in the safe mode (the layer's semantic firewall) and runs in a
  ``READ ONLY`` transaction; a write is translated in the raw mode, where
  the resource caps still hold.
* The target is behind a transaction-mode pooler, so a session setting
  never survives a transaction: the translated plan sets ``search_path`` and
  ``statement_timeout`` with ``SET LOCAL`` in every transaction, and nothing
  here issues a plain ``SET``. AGE is in the server's
  ``shared_preload_libraries`` (the layer's README), so no ``LOAD 'age'``
  is sent, as ``rocketride_graph`` sent none.
* The pooled server connection was another client's a moment before, and
  what that client made outlives its transaction (a held cursor, a
  temporary table, a prepared statement under the name a plan prepares, a
  LISTEN, a session advisory lock, a session-level SET). The first message
  of every transaction starts with the session reset (:func:`opening_reset`)
  and carries :data:`~ai.common.database.statements.SESSION_CLEAR` after its
  bound, and the bound before every COMMIT carries the clear too: no round
  trip more (:func:`opens_transaction`, :func:`commits_cleared`).
* One transaction per call (C9): every operation commits or rolls back
  before it returns. A row cap or a size cap is checked before the commit,
  so a write whose result is over either saves nothing.
* One deadline per call (:class:`Operation`): its ``timeout``
  from its start, across every statement, FETCH and the COMMIT, each sent
  after ``SET LOCAL statement_timeout`` of the time left; the decoding of
  its rows is held to it too. ``cancel`` (``Backend.cancel``) stops it from
  another thread: the gate's CancelRequest, then the socket shut and the
  gate severed after :data:`CANCEL_GRACE` seconds (its reservation kept
  counted until the worker lets go: :func:`sever`).
* The connection goes through the doors' PostgreSQL gate (:mod:`.pg_gate`):
  every message libpq reads is framed and bounded before it does.
  Each statement is held to the cap (``Gate.arm_default``), its pool waits
  to the operation's deadline or the pool's own ceiling
  (``RR_DOORS_POOL_WAIT``), the earlier; a statement whose rows the gate
  NULLed is refused before a row of it is read (:func:`gate_check`): as the
  overflow it is, or for memory ``busy`` before any row of the operation
  moved and ``timeout`` after (the call rolled back either way), and the
  operation's reservation in the byte pool goes back when it ends. No
  operation is cancelled for memory.
* A reply keeps each row as its JSON bytes (``RawJSON``, :func:`_raw_row`),
  its Python objects let go as it is shaped, as the database door keeps
  its rows. Before a row is decoded, the most its shaping holds
  (:func:`_shaping_bound`, from its text) is reserved; after, what it keeps
  (its bytes) stays reserved, before the commit, so a reply the pool cannot
  hold is refused with nothing committed. At the operation's end that much
  moves to the reply (``Gate.hand_over``), counted until the listener has
  written its frame.
* ``$name`` parameters bind through the plan's prepared statement, never
  into the query text, and a failed ``EXECUTE`` frees its prepared
  statement in the same transaction.
* A plan's result is bounded in bytes on the server
  (:func:`byte_guard`): the select is wrapped so the server sends at most
  :data:`~ai.egress.doors.backend.MAX_RESULT_BYTES` of values; the row that
  passes the cap, and every row after it, comes as NULLs and a flag, and
  the reader refuses the first such row and closes the cursor. No batch of
  a cursor can hold more values than that, whatever the rows' sizes.

A target without Postgres (OSS with no broker, a SQLite file) is refused at
the handle's opening with the C26 sentence.

The reflected schema of a graph is cached per (target, graph) for
:data:`SCHEMA_TTL` seconds in one module-level cache, which every handle of
the server process shares; ``refresh`` and a write query drop the entry.
One schema has a fixed largest size (:data:`SCHEMA_PROPERTY_LIMIT` and its
neighbours, a cut told in the reply), and the cache holds at most
:data:`SCHEMA_CACHE_BYTES` of them.

Nothing here logs a DSN, a password, a statement or its bound values, and
no reply carries a DSN, a password or the statement: a database error is
answered with its primary sentence only
(:func:`ai.common.database.db_global_base.format_db_error`), and the driver's
exception is never chained onto the one raised, so a traceback of it
carries no statement either. That sentence is the database's own and may
quote a value the query bound (an agtype cast's ``invalid input syntax``
names the text it could not read): the node's own value, sent back to the
node.
"""

from __future__ import annotations

import json
import logging
import math
import re
import secrets
import socket
import sys
import threading
import time
from collections import OrderedDict
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from ai.common.database.db_global_base import format_db_error
from ai.common.database.statements import SESSION_CLEAR, _op, session_reset
from ai.common.graph.age import (
    CAPABILITY_TABLES,
    DEFAULT_AGE_VERSION,
    AgeTranslationError,
    FirewallConfig,
    TranslatedQuery,
    TranslateMode,
    decode_agtype,
    decode_row,
    translate,
)
from ai.common.graph.age.decode import MAX_AGTYPE_TOKENS, MAX_AGTYPE_VALUE_BYTES, AgtypeTooLarge
from ai.common.graph.age.emit import VALID_GRAPH_NAME

from .backend import (
    forget_frames,
    KIND_BUSY,
    KIND_OVERFLOW,
    KIND_QUERY,
    KIND_TIMEOUT,
    MAX_RESULT_BYTES,
    MAX_ROWS,
    DROP_CONNECTION_AFTER_ROW_BYTES,
    DoorConnectFailure,
    DoorMemoryFailure,
    DoorQueryFailure,
    DoorRefusal,
    Target,
    wire_length,
)
from . import RawJSON
from .agtype_json import Fallback, OverBound, row_json
from .charge import Charge, Reply
from .memory import (
    LIMIT_OVERSIZE,
    LIMIT_POOL,
    OPERATION_CEILING,
    WaitBudget,
    gate_limit,
    gate_wait_limit,
    gate_waited,
    short_of,
    waits_took_timeout,
)
from .service import WRITE_SLICE
from .pg_gate import (
    FLAG_MEMORY,
    FLAG_OVER_CAP,
    Gate,
    GateRefusal,
    gate_largest,
    libpq_timeout,
    memory_words,
    open_gate,
    waited_words,
)
from .values import decode_params, encode_rows

_log = logging.getLogger(__name__)

#: How a graph or vector connection opens its gate: by a module name, so a test can stand one in.
_open_gate = open_gate

# ==== Defaults and bounds ====================================================

#: The graph a call addresses when it names none; the provisioner creates it in every database.
DEFAULT_GRAPH = 'rocketride'

#: Rows a query may return when the call names no ``maxRows``.
DEFAULT_MAX_ROWS = 1000

#: The longest statement timeout a graph query may ask for, in seconds: rocketride_graph's own maximum
#: (its query_timeout_ms takes up to 600,000), so the door cuts no query the node runs today (the
#: parity rule). The database door's cap stays backend.MAX_TIMEOUT (300).
MAX_GRAPH_TIMEOUT = 600.0

#: Marks a schema whose label listing failed: answered empty, never cached.
_UNREFLECTED = '_unreflected'

#: An operation's timeout in seconds when the call names none (every operation's, as the gateway's deadline is).
DEFAULT_TIMEOUT = 30.0
DEFAULT_TIMEOUT_MS = int(DEFAULT_TIMEOUT * 1000)

#: The bound sent before every statement an operation sends, every FETCH and its COMMIT (Backend.cancel's
#: interface): the operation's time left in milliseconds, bound as an integer. A statement that set
#: statement_timeout itself (a plan's own SET LOCAL) bounds nothing after it: the next statement is bounded again.
SET_TIME_LEFT = 'SET LOCAL statement_timeout = %s'

#: The same bound in a statement's own simple-query string, ``SET LOCAL statement_timeout = <ms>; <statement>``:
#: one round trip, as before the bound. psycopg2 binds the values client-side into the string and the cursor holds
#: the last statement's result; the prefix is digits and words only, so the statement's own ``%`` read as before.
#: :data:`SET_TIME_LEFT` goes alone only where the statement cannot carry it: a server-side cursor's DECLARE and
#: FETCH (psycopg2 writes those itself) and the COMMIT (``connection.commit``).
BOUND_PREFIX = 'SET LOCAL statement_timeout = {ms:d}; '

#: The bound of a statement that frees what a failed plan leaves (its prepared statement, which survives ROLLBACK):
#: sent past the deadline too, so a prepared statement never outlives its operation on a pooled session.
CLEANUP_TIMEOUT_MS = 1000

#: Seconds ``cancel`` gives the driver's own cancel to end the running operation before it shuts the operation's
#: socket (Backend.cancel's grace).
CANCEL_GRACE = 1.0

#: The words of a graph operation past its deadline or cancelled at it.
TIME_OVER = 'the graph operation ran over its timeout of {seconds:g} s and was stopped'

#: Seconds a reflected schema is served from the cache.
SCHEMA_TTL = 60.0

#: Entries the schema cache holds at most; past it the least recently used goes first.
SCHEMA_CACHE_LIMIT = 1024

#: Bytes the schema cache holds at most, counted as its schemas' Python objects (:func:`_schema_bytes`); past it
#: the least recently used entry goes first. The cache is shared by every handle of the process and has no
#: operation to be charged to, so it sits beside the byte pool with a fixed size of its own. A usual schema (tens
#: of labels of tens of properties) holds some tens of KB, so 16 MiB keeps hundreds of them, and at least three at
#: the per-schema caps' worst (about 5 MiB: 4,096 pairs whose names are 256 four-byte characters), while staying
#: under 1% of the default 2 GiB pool.
SCHEMA_CACHE_BYTES = 16 * 1024 * 1024

#: Vertex labels and edge labels reflected at most per graph (``rocketride_graph``'s bounds).
SCHEMA_LABEL_LIMIT = 200
SCHEMA_REL_LIMIT = 100

#: ``[property, type]`` pairs listed at most for one vertex label, for one schema in all, and the longest property
#: name listed, in characters. A sample is one vertex's properties map, which a tenant may make as wide as a row
#: holds; these keep one schema far below a 65 MiB frame (about 1 MiB of ASCII JSON, a few MiB of wide characters)
#: and a cached one small (:data:`SCHEMA_CACHE_BYTES`). A label cut by them is told in the reply, never answered as
#: whole (:meth:`GraphBackend._reflect_schema`).
SCHEMA_PROPERTY_LIMIT = 256
SCHEMA_PAIR_LIMIT = 4096
SCHEMA_KEY_CHARS = 256

#: Seconds a connect may take, so an unreachable pooler fails fast (``rocketride_graph``'s value).
CONNECT_TIMEOUT = 3

#: The fixed sentence of a connect or login failure: never the driver's text, which names the host,
#: its address, the port, the role and the database.
CONNECT_FAILED = 'cannot connect to the graph database'

#: The warning ``rocketride_graph`` gave the pipeline (rocketlib ``warning()``) when the database's AGE version
#: has no Cypher rules of its own; the door answers it in the reply's ``warnings``, on ``info``
#: and on the first query of a handle, so the node can warn as it did.
AGE_VERSION_WARNING = 'no Cypher rules for Apache AGE {version}; using the strict AGE {default} rules'

#: Rows a server-side cursor fetches in one round trip at most.
FETCH_BATCH = 500

#: A row larger than this, as encoded JSON, ends batching: from it on every fetch takes one row.
#: Below it a batch is as many rows as fit the room left under :data:`MAX_RESULT_BYTES` at this size each. The
#: bytes a result sends are bounded on the server (:func:`byte_guard`), so this rule shapes round trips only:
#: no batch can hold more than the server sends, at most :data:`MAX_RESULT_BYTES` of values.
FETCH_ROW_THRESHOLD = MAX_RESULT_BYTES // FETCH_BATCH

#: The server-side (named) cursor a plan's rows are read through: ``DECLARE`` takes a query only,
#: so a plan with ``$params`` (its rows come from ``EXECUTE``) reads through the plain cursor instead. Both
#: selects are byte-guarded on the server (:func:`_size_guarded`).
_ROWS_CURSOR = 'rr_graph_rows'

#: How the translation layer's select begins (``SELECT * FROM cypher('<graph>', ...) AS (c0 agtype, ...)``).
_SELECT_HEAD = 'SELECT * FROM cypher('

#: An agtype value as the text the byte guard sizes (``byte_guard``'s ``text_of``): agtype's own output
#: function, the one that writes every agtype value the server sends, read back as text (``textin(<type>_out(v))``,
#: the idiom for any type's text form). Not ``v::text``: AGE's cast to text (``agtype_to_text``) takes scalars,
#: lists and maps only, and fails for a vertex, an edge or a path ("agtype_value_to_text: unsupported argument
#: agtype 6", 7, 8; on AGE 1.8.0), which every ``RETURN n`` holds. ``agtype_out`` is agtype's type output
#: function (``CREATE TYPE agtype (OUTPUT = ag_catalog.agtype_out, ...)``), so it writes every value of the type,
#: ``{...}::vertex``, ``{...}::edge`` and ``[...]::path`` among them, and what it writes is exactly the text a
#: row's value reaches the door as: the size counted is the size sent.
AGTYPE_TEXT = 'pg_catalog.textin(ag_catalog.agtype_out({}))'

#: What may follow the AS list of a plan's select: nothing, or the outer limit the caller asked for.
_LIMIT_TAIL = re.compile(r'( LIMIT \d+)?')

#: The refusal of a plan the byte guard does not recognise (fail closed: unguarded, its bytes are unbounded).
GUARD_SHAPE = 'the graph plan is not of the shape the door can bound in size; nothing was run'

#: The overflow of a result past :data:`MAX_RESULT_BYTES`.
_OVER_BYTES = 'the result is over {mib} MiB; nothing was committed'

#: The refusal of a target that is not Postgres (C26).
GRAPH_NEEDS_AGE = 'the graph door needs Postgres with Apache AGE; set RR_DB_BROKER_URL and RR_DB_BROKER_TOKEN'

#: A target database that is Postgres but has no AGE.
NO_AGE_EXTENSION = 'the graph database does not have the Apache AGE extension installed'

# SQLSTATEs read off a failure: a statement over its timeout, and a schema
# (an AGE graph is one) that already exists.
_PG_QUERY_CANCELED = '57014'
_PG_DUPLICATE_SCHEMA = '42P06'


# ==== The schema cache =======================================================


def _schema_bytes(schema: Dict[str, Any]) -> int:
    """
    What one reflected schema holds as Python objects, from its strings' and lists' own sizes (no copy is made).

    Each label's name, list and pairs (a two-slot list, its slot in the
    label's list, and its two strs), and each edge's dict and three strs. The
    type names are shared strs and are counted anyway, which errs high.

    Args:
        schema: ``{nodes: {label: [[property, type]]}, edges: [{type, start, end}]}``, and the cut's keys if any.

    Returns:
        Bytes.
    """
    size = sys.getsizeof(schema)
    nodes = schema.get('nodes') or {}
    size += sys.getsizeof(nodes)
    for label, pairs in nodes.items():
        size += sys.getsizeof(label) + sys.getsizeof(pairs)
        for pair in pairs:
            size += sys.getsizeof(pair) + sum(sys.getsizeof(part) for part in pair)
    edges = schema.get('edges') or []
    size += sys.getsizeof(edges)
    for edge in edges:
        size += sys.getsizeof(edge) + sum(sys.getsizeof(part) for part in edge.values())
    counts = schema.get('propertyCounts') or {}
    size += sys.getsizeof(counts) + sum(sys.getsizeof(label) + 32 for label in counts)
    label_counts = schema.get('labelCounts') or {}
    size += sys.getsizeof(label_counts) + sum(sys.getsizeof(kind) + 32 for kind in label_counts)
    return size


class _SchemaCache:
    """
    Reflected schemas keyed by (target key, graph), each served for a bounded time.

    Bounded twice: by entries (``limit``) and by what they hold in bytes
    (``max_bytes``, :func:`_schema_bytes`), the least recently used going
    first past either; an expired entry is swept as a new one is kept, and a
    schema larger than the whole cap is answered and never kept. A key the
    cache let go is reflected again on its next read, so a lookup past the
    cap still answers the schema as it is.

    Thread-safe: every handle's worker reads and writes it. A miss reflects
    outside the lock, so one slow reflection holds up no other target; two
    handles missing the same key at once both reflect, and the later answer
    is kept.
    """

    def __init__(
        self,
        ttl: float,
        limit: int,
        clock: Callable[[], float] = time.monotonic,
        max_bytes: int = SCHEMA_CACHE_BYTES,
    ) -> None:
        """
        Build an empty cache.

        Args:
            ttl: Seconds an entry is served.
            limit: Entries kept at most.
            clock: The monotonic clock the ages are read from.
            max_bytes: Bytes the entries hold at most (:func:`_schema_bytes`).
        """
        self.ttl = ttl
        self.limit = limit
        self.clock = clock
        self.max_bytes = max_bytes
        # Each entry: when it was stored, the schema, and what it holds
        self._entries: 'OrderedDict[Tuple[str, str], Tuple[float, Dict[str, Any], int]]' = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()

    @property
    def bytes(self) -> int:
        """What the entries hold now, in bytes (:func:`_schema_bytes`)."""
        return self._bytes

    def __len__(self) -> int:
        """Entries held now."""
        return len(self._entries)

    def _forget(self, key: Tuple[str, str]) -> None:
        """Drop ``key``'s entry and its bytes; the caller holds the lock."""
        entry = self._entries.pop(key, None)
        if entry is not None:
            self._bytes -= entry[2]

    def get(self, key: Tuple[str, str]) -> Optional[Dict[str, Any]]:
        """Return the live entry for ``key``, or None (an expired entry is dropped)."""
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            stored, schema, _ = entry
            if self.clock() - stored >= self.ttl:
                self._forget(key)
                return None
            self._entries.move_to_end(key)
            return schema

    def put(self, key: Tuple[str, str], schema: Dict[str, Any]) -> None:
        """Keep ``schema`` for ``key``: expired entries swept, the least recently used dropped past either bound."""
        size = _schema_bytes(schema)
        with self._lock:
            self._forget(key)
            now = self.clock()
            for old in [old for old, (stored, _, _) in self._entries.items() if now - stored >= self.ttl]:
                self._forget(old)
            if size > self.max_bytes:
                # Answered, never kept: it would push out every other target's schema and still not fit
                return
            self._entries[key] = (now, schema, size)
            self._bytes += size
            while len(self._entries) > self.limit or self._bytes > self.max_bytes:
                _, (_, _, dropped) = self._entries.popitem(last=False)
                self._bytes -= dropped

    def drop(self, key: Tuple[str, str]) -> None:
        """Forget ``key``; nothing happens when it is not held."""
        with self._lock:
            self._forget(key)

    def clear(self) -> None:
        """Forget every entry."""
        with self._lock:
            self._entries.clear()
            self._bytes = 0


#: The one schema cache of the server process.
SCHEMAS = _SchemaCache(SCHEMA_TTL, SCHEMA_CACHE_LIMIT)


# ==== The driver =============================================================


def libpq_url(url: str) -> str:
    """
    Turn a target's SQLAlchemy URL into the URL libpq reads.

    ``postgresql+psycopg2://...`` names its driver; psycopg2 wants the bare
    ``postgresql://...``. Everything after the scheme is kept as it is.

    Args:
        url: The target's URL.

    Returns:
        The libpq URL.
    """
    scheme, sep, rest = url.partition('://')
    if sep and scheme.split('+', 1)[0] in ('postgresql', 'postgres'):
        return 'postgresql://' + rest
    return url


def _driver_connect(dsn: Optional[str] = None, **kwargs: Any) -> Any:
    """Open a psycopg2 connection (imported here: only a Postgres target needs the driver)."""
    import psycopg2

    return psycopg2.connect(dsn, **kwargs)


class PoolWaitFailure(DoorMemoryFailure):
    """
    A statement whose rows the byte pool could not take within its wait's bound: ``busy`` or ``timeout``.

    Its own class, so the vector door's own transaction tells it from a
    statement timeout (its words stay the pool's, never the timeout's); a
    memory refusal (class ``memory``), its words naming the limit that held
    it (:func:`~.pg_gate.memory_words`).
    """


def gate_check(gate: Optional[Gate], over: Callable[[], Exception], *, door: str, moved: bool = False) -> None:
    """
    Refuse a statement whose rows the PostgreSQL gate NULLed, before any of its rows is read.

    Called right after a statement or a FETCH returns: the gate's flag is that cycle's. A pool wait is
    answered exactly for where the operation stands: its call is rolled back either way, so
    before any row of it moved nothing changed (``busy``); after, its rows had begun to arrive
    (``timeout``), each in :func:`~.pg_gate.memory_words` naming the limit that held them
    (:meth:`~.pg_gate.Gate.memory_limit`). Inside the vector door's own transaction the door answers the
    second ``aborted`` (``_fail_in_outer``).

    Args:
        gate: The connection's gate; None (a connection with none, a test's) checks nothing.
        over: The door's own overflow failure, in its existing words.
        door: ``graph`` or ``vector``, for the words.
        moved: Rows of the operation had moved before this statement (an earlier batch kept); the gate's
            own count of rows forwarded before its flag (``Gate.flagged_rows``) is added.

    Raises:
        Exception: ``over()`` when the rows passed the door's budget (``over_cap``).
        PoolWaitFailure: ``busy`` or ``timeout`` when they waited for the byte pool past its bound (``memory``).
    """
    flag = gate.flagged() if gate is not None else None
    if flag == FLAG_OVER_CAP:
        raise over()
    if flag == FLAG_MEMORY:
        rows = getattr(gate, 'flagged_rows', None)
        limit = gate_limit(gate)
        if moved or (callable(rows) and rows() > 0):
            raise PoolWaitFailure(KIND_TIMEOUT, memory_words(door, limit, moved=True))
        raise PoolWaitFailure(KIND_BUSY, memory_words(door, limit))


def sever(conn: Any, gate: Optional[Gate]) -> None:
    """
    The cancel's last step (Backend.cancel): the connection's socket shut, then its gate severed (both sides).

    The gate ends but keeps what its operation reserved counted
    (:meth:`~.pg_gate.Gate.sever`): the worker may still hold the row it was
    shaping when the grace ran out, and gives the bytes back in its own
    ``finally`` (its gate's release, then its close), never before.

    Never raises.

    Args:
        conn: The psycopg2 connection.
        gate: Its gate, or None.
    """
    shut_socket(conn)
    if gate is not None:
        _quietly(lambda: gate.sever())


def _close_quietly(conn: Any) -> None:
    """Close a connection, swallowing whatever the close raises."""
    try:
        conn.close()
    except Exception as caught:
        forget_frames(caught)
        pass


def _rollback_quietly(conn: Any) -> None:
    """Roll back a connection's transaction, swallowing whatever the rollback raises."""
    try:
        conn.rollback()
    except Exception as caught:
        forget_frames(caught)
        pass


# ==== The pooled session's clear ==============================================

#: libpq's transaction status (``PQtransactionStatus``, psycopg2's ``connection.info.transaction_status``) of a
#: connection with no transaction open: the next statement opens one (psycopg2 sends its BEGIN first).
TRANSACTION_IDLE = 0

#: libpq's transaction status of a connection inside a transaction that has not failed.
TRANSACTION_OPEN = 2


def _transaction_status(conn: Any) -> Optional[int]:
    """
    The transaction status libpq reports for a psycopg2 connection; None when the connection gives none.

    A connection that cannot say (closed, or a stand-in with no ``info``)
    gives None, and nothing is cleared on it.

    Args:
        conn: The psycopg2 connection (or None).

    Returns:
        The status, or None.
    """
    try:
        status = getattr(getattr(conn, 'info', None), 'transaction_status', None)
    except Exception as caught:
        forget_frames(caught)
        return None
    return status if isinstance(status, int) and not isinstance(status, bool) else None


def opens_transaction(conn: Any) -> bool:
    """
    Whether the next statement on ``conn`` opens its transaction: it then carries :data:`SESSION_CLEAR`.

    Behind a transaction pooler a unit's server connection was another
    client's a moment before, and what that client made outlives its
    transaction: a held cursor, a temporary table that shadows a real one, a
    prepared statement, a LISTEN, a session advisory lock. The clear goes into
    the message the door sends first in the transaction, after its bound, so
    it costs no round trip.

    Args:
        conn: The psycopg2 connection the next statement goes on.

    Returns:
        True when libpq reports no transaction open on it.
    """
    return _transaction_status(conn) == TRANSACTION_IDLE


def opening_reset(conn: Any) -> str:
    """
    The session reset an opening message starts with: settings back to the role's, the tracked ones to libpq's.

    It goes BEFORE the operation's bound, which a RESET ALL would undo
    (:func:`~ai.common.database.statements.session_reset`; the pooler-tracked
    settings are read from libpq, no round trip).

    Args:
        conn: The psycopg2 connection the opening message goes on.

    Returns:
        The ``;``-chain, with no ``%`` in it (the bound's ``%s`` is interpolated in the same string).
    """
    return session_reset(getattr(conn, 'get_parameter_status', None))


def commits_cleared(conn: Any) -> bool:
    """
    Whether the bound before a COMMIT on ``conn`` carries :data:`SESSION_CLEAR`.

    So nothing the unit made sits on the pooled server connection after it,
    at no round trip more. Only inside a transaction that has not failed: a
    failed one takes no statement, and its rollback ends what it made.

    Args:
        conn: The psycopg2 connection about to commit.

    Returns:
        True when libpq reports a transaction open and not failed on it.
    """
    return _transaction_status(conn) == TRANSACTION_OPEN


# ==== One operation: its deadline and its cancel (Backend.cancel) =================


def _now() -> float:
    """The monotonic clock every operation's deadline is read on."""
    return time.monotonic()


def _quietly(fn: Callable[[], Any]) -> None:
    """Call ``fn``, swallowing whatever it raises (a cancel never raises)."""
    try:
        fn()
    except Exception as caught:
        forget_frames(caught)
        pass


def shut_socket(conn: Any) -> None:
    """
    Shut a psycopg2 connection's socket under the statement blocked on it, so the blocked call returns.

    psycopg2's ``close`` waits for the statement running on the connection
    (it holds the connection's lock across the call), so the socket is shut
    through a duplicate of its descriptor instead; the operation's own
    thread then closes the connection. Never raises.

    Args:
        conn: The psycopg2 connection.
    """
    try:
        sock = socket.fromfd(conn.fileno(), socket.AF_INET, socket.SOCK_STREAM)
    except Exception as caught:
        forget_frames(caught)
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    finally:
        sock.close()


class Operation:
    """
    One backend's running operation: its deadline, the bound of its next statement, and its cancel.

    The backend's worker brackets each call with :meth:`start` and :meth:`end`
    and names the connection the call runs on with :meth:`attach` (the
    driver's cancel, and the shut of its socket). :meth:`cancel` is
    ``Backend.cancel``: thread-safe, idempotent, never raises. It runs the
    driver's cancel on a thread of its own (psycopg2's ``cancel`` opens a
    connection of its own, which can hang), and when the call has not ended
    within :data:`CANCEL_GRACE` seconds it shuts the socket. The connection is
    never used again: the worker drops it at :meth:`end`.

    Closing an attached connection goes through :func:`close_connection`, so
    a socket is never shut after its descriptor was let go, and a driver's
    cancel in flight never meets a closed connection.
    """

    def __init__(self, words: Callable[[float], str], fallback: Callable[[], float]) -> None:
        """
        Nothing runs yet.

        Args:
            words: The timeout's sentence, given the operation's seconds.
            fallback: The seconds a statement is bounded by outside an operation (a store used on its own).
        """
        #: Held to change the operation's state, and to close or shut its connection
        self.lock = threading.Condition()
        self._words = words
        self._fallback = fallback
        self._seq = 0
        self._running = False
        self._cancelled = False
        self._seconds = 0.0
        self._deadline = 0.0
        self._driver_cancel: Optional[Callable[[], Any]] = None
        self._shut: Optional[Callable[[], Any]] = None
        self._canceller: Optional[threading.Thread] = None

    def start(self, seconds: float) -> None:
        """Begin an operation of ``seconds``, its deadline that long from now (the call's thread)."""
        with self.lock:
            self._seq += 1
            self._running, self._cancelled = True, False
            self._seconds, self._deadline = seconds, _now() + seconds

    @property
    def seconds(self) -> float:
        """The latest operation's whole time in seconds (what its timeout's words name): 0 before any."""
        return self._seconds

    def deadline(self) -> Optional[float]:
        """The running operation's deadline on ``time.monotonic()`` (what its gate's pool waits end at); None outside one."""
        with self.lock:
            return self._deadline if self._running else None

    def end(self) -> bool:
        """End the operation (the call's thread); True when it was cancelled, and its connection must be dropped."""
        with self.lock:
            cancelled = self._cancelled
            self._running = self._cancelled = False
            self.lock.notify_all()
        return cancelled

    def attach(self, driver_cancel: Optional[Callable[[], Any]], shut: Optional[Callable[[], Any]] = None) -> None:
        """Name the connection operations run on: its driver's cancel, and how its socket is shut (if it can be)."""
        with self.lock:
            self._driver_cancel, self._shut = driver_cancel, shut

    def detach(self) -> None:
        """Forget the connection (it is being closed): a cancel then has nothing to cancel."""
        with self.lock:
            self._driver_cancel = self._shut = None

    @property
    def cancelled(self) -> bool:
        """Whether the running operation was cancelled."""
        return self._cancelled

    def expired(self) -> bool:
        """Whether the running operation was cancelled or its deadline has passed."""
        with self.lock:
            return self._running and (self._cancelled or _now() >= self._deadline)

    def seconds_left(self) -> float:
        """The running operation's seconds left (negative once past); outside one, the fallback's whole bound."""
        with self.lock:
            return self._deadline - _now() if self._running else self._fallback()

    def timeout(self) -> DoorQueryFailure:
        """The failure of an operation past its deadline or cancelled (``timeout``)."""
        return DoorQueryFailure(KIND_TIMEOUT, self._words(self._seconds if self._running else self._fallback()))

    def check(self) -> None:
        """
        Go on only while there is time left.

        Raises:
            DoorQueryFailure: The operation was cancelled or its deadline has passed (``timeout``).
        """
        if self.expired():
            raise self.timeout()

    def left_ms(self) -> int:
        """
        The next statement's bound: the time left in whole milliseconds, at least 1 (0 would be no bound at all).

        Raises:
            DoorQueryFailure: The operation was cancelled or its deadline has passed (``timeout``): nothing more is sent.
        """
        with self.lock:
            if not self._running:
                return max(1, int(self._fallback() * 1000))
            left = self._deadline - _now()
            over = self._cancelled or left <= 0
        if over:
            raise self.timeout()
        return max(1, math.ceil(left * 1000))

    def cancel(self) -> None:
        """
        Stop the running operation (``Backend.cancel``); nothing happens when none runs or it was cancelled already.

        The driver's cancel first (a connection through the PostgreSQL gate:
        the gate's own CancelRequest), then, when the operation has not ended
        within :data:`CANCEL_GRACE` seconds, the shut of its socket (and the
        gate severed), so the blocked call returns. Never raises.
        """
        try:
            with self.lock:
                if not self._running or self._cancelled:
                    return
                self._cancelled = True
                seq = self._seq
                if self._driver_cancel is not None:
                    self._canceller = threading.Thread(
                        target=_quietly, args=(self._driver_cancel,), name='doors-cancel', daemon=True
                    )
                    self._canceller.start()
                ended = self.lock.wait_for(lambda: not self._running or self._seq != seq, CANCEL_GRACE)
                if not ended and self._shut is not None:
                    _quietly(self._shut)
        except Exception as caught:
            forget_frames(caught)
            pass

    def settle(self) -> bool:
        """
        Wait, at most :data:`CANCEL_GRACE` seconds, for a driver's cancel in flight.

        Returns:
            True when none is in flight, so the connection may be closed; False
            when one still holds it (the connection is then let go unclosed:
            the driver closes it when the cancel lets go of it).
        """
        thread = self._canceller
        if thread is None:
            return True
        thread.join(CANCEL_GRACE)
        if thread.is_alive():
            return False
        self._canceller = None
        return True


def close_connection(op: Operation, conn: Any) -> None:
    """
    Close a connection an operation may be cancelling; never raises.

    Never under a driver's cancel in flight (psycopg2 frees what its cancel
    uses at close), and never between a cancel's look at the socket and its
    shut (the close is under the operation's lock).

    Args:
        op: The operation the connection is attached to.
        conn: The connection.
    """
    settled = op.settle()
    with op.lock:
        op.detach()
        if settled:
            _close_quietly(conn)


def _failure(exc: BaseException) -> Exception:
    """
    Turn whatever an operation raised into what the listener answers.

    A door error passes through. A translation error keeps its own message
    (it names the construct, the cap or the parameter, never a value). A
    database error keeps its primary sentence only, as ``format_db_error``
    writes it; a statement over its timeout is a ``timeout``, every other
    one a ``query``.

    Args:
        exc: What the operation raised.

    Returns:
        The exception to raise (``from None``, so the driver's is not chained).
    """
    if isinstance(exc, (DoorRefusal, DoorQueryFailure)):
        return exc
    if isinstance(exc, AgtypeTooLarge):
        # One result value over what the decoder takes: an overflow, as the byte cap's is
        return DoorQueryFailure(KIND_OVERFLOW, str(exc))
    if isinstance(exc, AgeTranslationError):
        return DoorQueryFailure(KIND_QUERY, str(exc))
    if getattr(exc, 'pgcode', None) == _PG_QUERY_CANCELED:
        return DoorQueryFailure(KIND_TIMEOUT, format_db_error(exc))
    return DoorQueryFailure(KIND_QUERY, format_db_error(exc))


# ==== Arguments ==============================================================


def _graph_arg(args: Dict[str, Any], *, required: bool = False) -> str:
    """
    Return the call's graph name, checked against the translation layer's identifier rule.

    A graph name reaches SQL text only inside ``cypher('<graph>', ...)``, so
    it is held to the rule the layer applies there (``VALID_GRAPH_NAME``),
    after the surrounding whitespace ``rocketride_graph`` stripped.

    Raises:
        ValueError: No name where one is required, or not an identifier.
    """
    value = args.get('graph')
    if value is None:
        if required:
            raise ValueError('graph is required')
        return DEFAULT_GRAPH
    if not isinstance(value, str):
        raise ValueError('graph must be a string')
    name = value.strip()
    if not VALID_GRAPH_NAME.fullmatch(name):
        raise ValueError(
            'graph must be an identifier: letters, digits and underscores, '
            'not starting with a digit, at most 63 characters'
        )
    return name


def _bool_arg(args: Dict[str, Any], key: str, default: bool) -> bool:
    """Return a boolean argument, or ``default`` when it is absent."""
    value = args.get(key)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ValueError(f'{key} must be true or false')
    return value


def _max_rows_arg(args: Dict[str, Any]) -> int:
    """
    Return the call's row cap.

    Raises:
        ValueError: Not a whole number of at least 1.
        DoorQueryFailure: Over :data:`MAX_ROWS` (``overflow``), before anything runs.
    """
    value = args.get('maxRows')
    if value is None:
        return DEFAULT_MAX_ROWS
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError('maxRows must be a whole number of at least 1')
    if value > MAX_ROWS:
        raise DoorQueryFailure(KIND_OVERFLOW, f'maxRows is over the cap of {MAX_ROWS} rows')
    return value


def _timeout_ms_arg(args: Dict[str, Any]) -> int:
    """
    Return the call's statement timeout in milliseconds.

    A timeout over :data:`MAX_GRAPH_TIMEOUT` (the node's own maximum) is
    held to it.

    Raises:
        ValueError: Not a number of seconds above 0, or a whole number too large for a float
            (``10**400`` is valid JSON, and its OverflowError would be answered as a transport failure).
    """
    value = args.get('timeout')
    if value is None:
        value = DEFAULT_TIMEOUT
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not value > 0:
        raise ValueError('timeout must be a number of seconds above 0')
    try:
        seconds = float(value)
    except OverflowError:
        raise ValueError('timeout must be a number of seconds above 0 that a float can hold') from None
    return max(1, int(round(min(seconds, MAX_GRAPH_TIMEOUT) * 1000)))


def _op_seconds(args: Dict[str, Any]) -> float:
    """
    The operation's whole time in seconds, as the gateway's deadline reads it (``service._wait_seconds``).

    The call's ``timeout`` when it is a positive number, held to
    :data:`MAX_GRAPH_TIMEOUT`; else :data:`DEFAULT_TIMEOUT`. Never refuses:
    a ``query`` refuses a bad ``timeout`` itself (:func:`_timeout_ms_arg`).
    """
    value = args.get('timeout')
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            seconds = float(value)
        except OverflowError:
            return MAX_GRAPH_TIMEOUT
        if seconds > 0 and not math.isnan(seconds):
            return min(seconds, MAX_GRAPH_TIMEOUT)
    return DEFAULT_TIMEOUT


def _cypher_arg(args: Dict[str, Any]) -> str:
    """Return the call's Cypher text."""
    value = args.get('cypher')
    if not isinstance(value, str) or not value.strip():
        raise ValueError('cypher must be a non-empty string')
    return value


def _params_arg(args: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Return the call's ``$name`` values, decoded from their tagged form; None when there are none."""
    value = args.get('params')
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError('params must be an object of $name values')
    return decode_params(value) if value else None


def _row_size(row: Any) -> int:
    """One encoded row's bytes as JSON, with the comma that separates it from the next."""
    return len(json.dumps(row, separators=(',', ':'), ensure_ascii=False, default=str).encode('utf-8')) + 1


#: What one kept row costs beside its JSON bytes until its reply's frame is written: the ``RawJSON``
#: object's header, the reply list's slot, the comma after it, and its two pieces in the frame (the row and that
#: comma): their slots in the parts list and in the list of small pieces the listener gathers into a slice, and the
#: buffer ``bytes.join`` takes for each (``service._write_slices``; measured with tracemalloc, about 90 bytes).
ROW_OVERHEAD = sys.getsizeof(b'') + 8 + 1 + 2 * (8 + 8 + 112)

#: What one reply's frame holds beside its rows: the header's own pieces and the lists they sit in.
REPLY_OVERHEAD = 16 * 1024


def _framing(json_bytes: int) -> int:
    """
    What a reply of ``json_bytes`` of rows holds while the listener writes it, beside its rows.

    The slice of small pieces the listener joins into one write (at most
    ``service.WRITE_SLICE``), and :data:`REPLY_OVERHEAD`; nothing for no rows.

    Args:
        json_bytes: The rows' JSON bytes so far.

    Returns:
        Bytes.
    """
    return min(json_bytes, WRITE_SLICE) + REPLY_OVERHEAD if json_bytes > 0 else 0


#: The shaping bound's terms (:func:`_shaping_bound`), per byte of a value's text as Python holds it: the
#: text itself, the decoded strings in it, and the row's JSON as a str and as its bytes, each at most the text's size.
SHAPING_TEXT = 4

#: Per element of a value (each comma, each opened container, and the value itself): its object (at most a str's
#: header, 49 bytes) and its slot in the decoded container and in ``encode_rows``'s copy of it.
SHAPING_ELEMENT = 72

#: Per map entry (each colon): its key's str and its entry in the decoded dict and in the copy (about 47 bytes each).
SHAPING_ENTRY = 144

#: Per container (each ``[`` and ``{``): the decoded dict or list and its copy (an empty dict is 64 bytes).
SHAPING_CONTAINER = 144

#: What an annotated value's parse holds at its peak per token: the vendored ANTLR grammar's tokens, tree and
#: visitor, its objects included. Measured whole-process (working set) on values at the token or byte bound: 598 a
#: token (a dense list of ints), 625 (a path), 641 (a map of many keys), 684 (nested one-element lists); this rounds
#: the largest up.
ANTLR_TOKEN_BYTES = 704


def _annotated_tokens(text: str) -> int:
    """
    The tokens the annotated path's parse may build for ``text``: 0 when that path never parses it.

    ``json.loads`` takes a plain value; only a text with ``::`` can be
    annotated, and one over :data:`MAX_AGTYPE_VALUE_BYTES` is refused before
    the parse. A value and its separator are two tokens: twice its commas,
    colons and brackets (one inside a string counts too, which errs high),
    at most the token bound and the one check past it, where the parse stops.
    """
    if '::' not in text or len(text) > MAX_AGTYPE_VALUE_BYTES:
        return 0
    separators = text.count(',') + text.count(':') + text.count('[') + text.count('{')
    return min(2 * separators + 2, MAX_AGTYPE_TOKENS + 1024)


def _shaping_bound(values: Sequence[Any], *, parse: bool = True) -> int:
    """
    The most one row's shaping holds at once, from its values' agtype text, before a byte of it is decoded.

    Shaping a row decodes each value to Python objects (1 to 25 times the
    text, by its shape: measured with tracemalloc, about 1 for a long
    string, 5 for a list of ints, 24 for a list of empty maps), copies
    them into the reply's form (``encode_rows``) and writes the row's JSON
    once. No one factor of the text bounds that, so the bound counts what
    makes the objects: the text's bytes for the strings, and its commas,
    colons and brackets for the elements, entries and containers (a comma
    or a colon inside a string counts too, which errs high). Counted with
    ``str.count``: a pass over the text in C, before any object is made.

    On the old path (the writer's fallback) an annotated value (``::vertex`` ...)
    is parsed by the vendored ANTLR grammar, whose tokens and tree hold far
    more than the objects: up to about 340 MiB for one value at the token
    bound, against about 38 MiB the objects' count gives. Such a
    value is bounded by :data:`ANTLR_TOKEN_BYTES` a
    token instead, when that is more (``parse``).

    Args:
        values: The row's values as the cursor gave them (agtype text, or None for NULL).
        parse: The values may go to the ANTLR parse (the old path); False for the writer's own annotated parse, which
            builds the objects only.

    Returns:
        Bytes.
    """
    total = 0
    for text in values:
        if text.__class__ is not str:
            continue
        opens = text.count('[') + text.count('{')
        objects = (
            SHAPING_TEXT * sys.getsizeof(text)
            + SHAPING_ELEMENT * (text.count(',') + opens + 1)
            + SHAPING_ENTRY * text.count(':')
            + SHAPING_CONTAINER * opens
        )
        total += max(objects, ANTLR_TOKEN_BYTES * _annotated_tokens(text)) if parse else objects
    return total


def _text_bound(text: str) -> int:
    """What the writer's parse of an annotated value holds (:func:`_shaping_bound`, the objects: it uses no ANTLR)."""
    return _shaping_bound([text], parse=False)


def _raw_row(row: Any) -> RawJSON:
    """
    One encoded row as its reply bytes, its Python objects let go.

    The reply keeps each row as the ``RawJSON`` the frame writes as it is,
    so a reply holds its JSON's bytes and no more from its row's shaping to
    its frame written (a list of four million ints is 35 MB of JSON and
    over 140 MB as Python objects). The bytes are exactly ``json.dumps``'s
    for the row; the str is encoded straight into them (one copy).

    Args:
        row: The encoded row; the caller drops its own reference as this returns.

    Returns:
        The row's JSON.
    """
    return RawJSON(json.dumps(row, separators=(',', ':'), ensure_ascii=False, default=str), 'utf-8')


#: The refusal of a row whose shaping cannot fit what one operation may hold, after the pool's words for a
#: value too large (``memory.LIMIT_OVERSIZE``).
SHAPE_TOO_LARGE = (
    '{held_by} while it is shaped, so nothing of it was read; read the result in parts, with LIMIT and SKIP'
)


def _too_large_to_shape() -> DoorMemoryFailure:
    """
    The refusal of a row whose shaping bound passes what one operation may hold: class memory, overflow.

    Raised before a byte of the row is decoded, so the peak it would
    reach never happens. Its words are the pool's for a value too large
    (:func:`~.memory.short_of`, :data:`~.memory.LIMIT_OVERSIZE`), naming no
    number and no other party. Shaping agtype without the full parse into
    Python objects would remove it: the bound then
    falls to about the row's text.
    """
    return DoorMemoryFailure(KIND_OVERFLOW, SHAPE_TOO_LARGE.format(held_by=short_of(LIMIT_OVERSIZE, 'graph')))


def _over_bytes() -> DoorQueryFailure:
    """The overflow of a result past :data:`MAX_RESULT_BYTES`."""
    return DoorQueryFailure(KIND_OVERFLOW, _OVER_BYTES.format(mib=MAX_RESULT_BYTES // (1024 * 1024)))


def _batch_size(read: int, large: bool, size: int) -> int:
    """
    Rows the next fetch may take: round trips, not the bound on bytes.

    One until a row was read, and one for good once a row passed
    :data:`FETCH_ROW_THRESHOLD`; otherwise as many rows of that size as the
    room left under :data:`MAX_RESULT_BYTES` holds, at most :data:`FETCH_BATCH`.
    The server's byte guard (:func:`byte_guard`) is what bounds the bytes:
    whatever this asks for, the server sends at most the cap of values.

    Args:
        read: Rows read so far.
        large: Whether a row read so far passed :data:`FETCH_ROW_THRESHOLD`.
        size: Bytes of the result kept so far.
    """
    if not read or large:
        return 1
    return max(1, min(FETCH_BATCH, (MAX_RESULT_BYTES - size) // FETCH_ROW_THRESHOLD))


def _collect_rows(
    fetch: Callable[[int], List[Tuple[Any, ...]]],
    plan: TranslatedQuery,
    max_rows: int,
    *,
    before_fetch: Optional[Callable[[], None]] = None,
    check: Optional[Callable[[], None]] = None,
    kept: Optional[Callable[[int], None]] = None,
    shaping: Optional[Callable[[int, int, int], None]] = None,
    shaping_now: Optional[Callable[[int, int], bool]] = None,
    raw: bool = False,
    on_received: Optional[Callable[[int], None]] = None,
) -> Tuple[List[Any], bool]:
    """
    Read a plan's rows as they arrive: at most ``max_rows`` + 1 of them, each checked against the byte cap.

    The rows come from the byte-guarded select (:func:`_size_guarded`): each
    ends in the server's flag that the result's running size passed
    :data:`MAX_RESULT_BYTES` at or before it (its values then arrive NULL,
    as every later row's do), which is stripped by position; the first
    flagged row is refused as it arrives, and nothing more is fetched: the
    caller closes the cursor as the refusal passes it (:meth:`GraphBackend._run_plan`,
    ``finally``). Each row is also decoded, encoded
    and sized as JSON as it arrives, so a result over the cap by the door's
    own measure fails at the row that passes it, and the fetching stops
    there. A batch (:func:`_batch_size`) is one row to begin
    with, and one at a time once any row passed :data:`FETCH_ROW_THRESHOLD`.

    The decoding (a pure-Python parser) is held to the operation's time:
    ``check`` runs before each row is decoded, so a result that takes longer
    to decode than the operation has left stops at the row the time runs
    out on, and the parse of one value runs it every 1,024
    tokens, so one large value stops there too.

    Args:
        fetch: ``fetchmany`` of the cursor holding the plan's result.
        plan: The plan, for its column names.
        max_rows: Rows the result may hold; one more is read to tell a cut result.
        before_fetch: Called before each fetch: a server-side cursor's FETCH
            is a statement, bounded by the operation's time left. None for a
            plain cursor, whose rows libpq already holds.
        check: Called before each row is decoded, and inside each value's parse; raises when the operation's time
            is over.
        kept: Called after each batch with what the rows kept so far cost the pool until their reply's frame is
            written (the gate's reservation).
        shaping: Called around each row's shaping as ``shaping(bound, kept, 0)`` before it is decoded, ``bound``
            the most its shaping holds (:func:`_shaping_bound`), which the gate reserves first, and
            ``shaping(bound, kept, cost)`` once it is kept as ``cost`` bytes, the rest given back; ``kept`` is
            what the rows kept before it cost. The text writer waits for its steps only within the old path's bound
            for the row; past it a step is asked of ``shaping_now``.
        shaping_now: Called as ``shaping_now(bound, kept)`` for a text writer's step past the old path's bound:
            reserves it only when the pool grants it at once (True), never waiting, so the writer never waits
            longer than the old path would; False, or None, shapes the row the old way, which waits for its own
            bound as it always did.
        raw: Keep each row as its reply bytes (:func:`_raw_row`, a reply's rows); False keeps the objects (a
            reflection's own sample, read here and never answered).
        on_received: Called with each row's wire size (:func:`~.backend.wire_length`) as it arrives, before
            anything can refuse it: libpq received the row either way (the connection's buffer).

    Returns:
        The rows (at most ``max_rows``), and whether a row past ``max_rows`` was there.

    Raises:
        DoorQueryFailure: The rows passed the byte cap (``overflow``); the operation's time is over (``timeout``).
    """
    rows: List[Any] = []
    size = 2
    cost = 0
    read = 0
    large = False
    received: List[Any] = []
    values: Any = None
    row: Any = None
    try:
        while True:
            batch = min(max_rows + 1 - len(rows), _batch_size(read, large, size))
            if before_fetch is not None:
                before_fetch()
            received = list(fetch(batch))
            count = len(received)
            for index in range(count):
                # The batch lets each row's text go as it is shaped, so a row's text and its objects are not held after it
                item, received[index] = received[index], None
                read += 1
                if len(rows) == max_rows:
                    if kept is not None:
                        # The batch's rows kept before the cut are the reply's too
                        kept(cost + _framing(size - 2))
                    return rows, True
                *values, over = item
                del item
                if on_received is not None:
                    on_received(wire_length(values))
                if over:
                    raise _over_bytes()
                # What the row's shaping reserved, in steps, before each was written
                before = cost + _framing(size - 2)
                reserved = [0]
                # The old path's bound for the row, counted only when the writer asks for more than its floor
                # (SHAPING_TEXT a character of the row's text), which an ASCII row written no longer than its text
                # never does
                legacy = [SHAPING_TEXT * sum(len(text) for text in values if text.__class__ is str), 0]

                def grow(more: int, before: int = before, reserved: List[int] = reserved) -> None:
                    if shaping is not None and more > 0:
                        shaping(more, before, 0)
                        reserved[0] += more

                def grow_writer(
                    more: int,
                    grow: Callable[[int], None] = grow,
                    before: int = before,
                    reserved: List[int] = reserved,
                    legacy: List[int] = legacy,
                ) -> None:
                    try:
                        if shaping is not None and more > 0 and reserved[0] + more > legacy[0]:
                            if not legacy[1]:
                                # The row's values as this step reads them (called only while the row is written)
                                legacy[1] = _shaping_bound(values)
                            if reserved[0] + more > legacy[1]:
                                # Past the old path's bound only what the pool grants at once: a wait for the
                                # writer's larger reservation would spend the operation's time (and its one wait
                                # budget) that the old path's bound does not need, so the old path asks for its own,
                                # waiting as it always did
                                if shaping_now is None or not shaping_now(more, before):
                                    raise OverBound('the pool did not grant the writer at once past the old bound')
                                reserved[0] += more
                                return
                        grow(more)
                    except PoolWaitFailure:
                        # The wait for the writer's step ran out: the old path's bound is asked for in turn, on what
                        # is left of the operation's one wait budget, and refuses the row in these same words if not
                        # granted
                        raise OverBound('the pool did not grant the writer its step in time') from None
                    except DoorMemoryFailure as failure:
                        if failure.kind != KIND_OVERFLOW:
                            raise
                        # Too large for what the writer holds: the old path's own bound decides (it answers a row
                        # its bound fits, as it always did, and refuses one it does not in these same words)
                        raise OverBound('more than one operation may hold') from None

                if check is not None:
                    check()
                row = None
                if raw:
                    try:
                        # The row's JSON written from its text, no Python objects of its values
                        row = row_json(
                            plan.columns or [],
                            values,
                            grow=grow_writer,
                            room=MAX_RESULT_BYTES - size - 1,
                            over=_over_bytes,
                            bound=_text_bound,
                            check=check,
                        )
                    except Fallback as why:
                        # Not sure of the answer (each trigger pinned): the old path gives it, its reply or its error
                        _log.debug('graph door: a row is shaped the old way (%s)', why)
                if row is None:
                    if shaping is not None and reserved[0] > 0:
                        # What the text writer reserved goes back whole first (its output is dropped), so the old
                        # path's bound is asked for on its own: a pool with exactly that bound free grants it. A cost
                        # of 0 would ask for a bound, so it is settled as a step of one byte more that keeps one byte
                        shaping(reserved[0] + 1, before, 1)
                        reserved[0] = 0
                    grow(legacy[1] or _shaping_bound(values))
                    if check is not None and shaping is not None:
                        # The old path's bound may have waited in the pool's line: the time is checked again
                        # before the row is decoded, as it was after that bound before the text writer
                        check()
                    row = encode_rows([decode_row(plan, values, check=check)])[0]
                    if raw:
                        row = _raw_row(row)
                del values
                row_size = len(row) + 1 if raw else _row_size(row)
                size += row_size
                large = large or row_size > FETCH_ROW_THRESHOLD
                if size > MAX_RESULT_BYTES:
                    raise _over_bytes()
                rows.append(row)
                if shaping is not None:
                    framing = _framing(size - 2) - _framing(size - 2 - row_size)
                    shaping(reserved[0], before, row_size - 1 + ROW_OVERHEAD + framing)
                cost += row_size - 1 + ROW_OVERHEAD
            if kept is not None:
                # What the rows kept cost the pool until their frame is written: their reply bytes, and the slice of
                # them the listener joins to write
                kept(cost + _framing(size - 2))
            if count < batch:
                return rows, False
    except BaseException:
        # A failure's traceback keeps this frame: what the rows held goes as it leaves, never when the cycle
        # collector next runs (a refused collect would keep its raw row until then)
        rows.clear()
        received.clear()
        item = values = row = None  # noqa: F841 - the frame's last references
        raise


def _guard_suffix() -> str:
    """A fresh random suffix for one statement's internal names (a column of the result can never be called them)."""
    return secrets.token_hex(4)


def byte_guard(
    select: str,
    columns: Sequence[str],
    suffix: str,
    *,
    cap: int,
    running: bool = True,
    keep: Optional[str] = None,
    text_of: str = '(ROW({}))::pg_catalog.text',
) -> str:
    """
    ``select`` bounded in bytes on the server: no value past the cap is ever sent.

    The graph door's two paths and every PostgreSQL read of the vector door
    are wrapped by this one function. ``columns`` are the select's output
    columns the reader uses, in order. Each row's size is those values'
    lengths as text, computed once per row in the innermost wrapper
    (``OFFSET 0`` keeps the planner from pulling it up into the next level,
    where each use would compute it again), and a window sums it up to the
    current row::

        SELECT CASE WHEN (rr_total_<s> OPERATOR(pg_catalog.<=) <cap>) THEN rr_run_<s>.c0 END AS c0, ...,
               (rr_total_<s> OPERATOR(pg_catalog.>) <cap>) AS rr_over_<s>
          FROM (SELECT rr_sized_<s>.*, sum(rr_row_<s>) OVER (ROWS BETWEEN UNBOUNDED PRECEDING
                                                              AND CURRENT ROW) AS rr_total_<s>
                  FROM (SELECT rr_src_<s>.c0, ..., (<size>) AS rr_row_<s>
                          FROM (<select>) AS rr_src_<s> [WHERE <keep>] OFFSET 0) AS rr_sized_<s>) AS rr_run_<s>

    where ``<size>`` is ``COALESCE(octet_length(<text of c0>)::int8, 0)
    OPERATOR(pg_catalog.+) ...`` (``text_of``; every function, type and
    operator schema-qualified: the tenant's ``search_path`` picks none of
    them). From the row whose running size passes the cap on,
    every row is sent with each value NULL and the last column true: the
    wire carries at most ``cap`` bytes of values, and the data of the
    crossing row (an over-cap row of any size) and of every row after it
    never. The reader refuses the first flagged row and closes its cursor
    at once, so the server reads no further than that fetch.

    No row is filtered out by the cap: a ``WHERE``
    on the running total passed no row after the crossing one, so a
    server-side ``FETCH`` of n rows that held it went on scanning the whole
    rest of the result for rows that never came, up to the statement
    timeout, and a large read answered ``timeout`` instead of ``overflow``.
    Rows past the crossing cost a few bytes each (NULLs and the flag), and a
    ``FETCH`` returns as soon as it has its n rows. A row within the cap
    keeps its columns' names, order and types (``CASE`` keeps its operand's
    type), and gains one column, the flag, last, which the reader strips by
    position. ``keep`` stays a ``WHERE``: it filters by the reader's own
    rule, not by the cap.

    Order: no wrapper sorts. A window with neither ``PARTITION BY`` nor
    ``ORDER BY`` reads its input in the order the subquery returns it, and
    PostgreSQL's executor adds no sort where no ``ORDER BY`` asks for one (a
    filter and ``OFFSET 0`` pass rows through in order), so the rows leave in
    the order ``select`` gave them: an ``ORDER BY`` inside it holds.

    Args:
        select: The statement whose rows are read.
        columns: The output columns the reader uses, by name: the only ones sent.
        suffix: The random suffix of the internal names (:func:`_guard_suffix`), so no column of
            ``select`` can be called them.
        cap: The bytes of values the result may hold.
        running: True: the cap is the whole result's (rows the reader keeps). False: each row's
            alone, for a reader that keeps none of them whole (no window; an over-cap row is sent
            as NULLs and the flag).
        keep: A condition on ``select``'s columns: rows failing it are neither sent nor counted
            (rows the reader would leave out unread).
        text_of: How a column's value becomes the text it is sized as, ``{}`` standing for the
            column. By default (the vector door's columns) the text of a one-column row of it:
            ``record_out`` writes the value with its type's own output function, the one that writes
            it on the wire, so the size counted is never less than the size sent. Not ``col::text``:
            the owner of a type (a composite or an enum a tenant made, a column altered to it) can
            ``CREATE CAST`` it to text with a function that answers less than the value;
            no one but a superuser can cast a record. The graph door's agtype needs its own output
            function (:data:`AGTYPE_TEXT`).

    Returns:
        The guarded statement.
    """
    src, sized, run = f'rr_src_{suffix}', f'rr_sized_{suffix}', f'rr_run_{suffix}'
    row, total, over = f'rr_row_{suffix}', f'rr_total_{suffix}', f'rr_over_{suffix}'
    # Every operator in pg_catalog (_op); the OPERATOR() form's generic precedence is parenthesised away
    le, gt = _op('<='), _op('>')
    size = f' {_op("+")} '.join(
        f'COALESCE(pg_catalog.octet_length({text_of.format(f"{src}.{column}")})::pg_catalog.int8, 0)'
        for column in columns
    )
    picked = ', '.join(f'{src}.{column}' for column in columns)
    where = f' WHERE {keep}' if keep else ''
    inner = f'SELECT {picked}, ({size}) AS {row} FROM ({select}) AS {src}{where} OFFSET 0'
    if not running:
        values = ', '.join(
            f'CASE WHEN ({row} {le} {int(cap)}) THEN {sized}.{column} END AS {column}' for column in columns
        )
        return f'SELECT {values}, ({row} {gt} {int(cap)}) AS {over} FROM ({inner}) AS {sized}'
    values = ', '.join(f'CASE WHEN ({total} {le} {int(cap)}) THEN {run}.{column} END AS {column}' for column in columns)
    return (
        f'SELECT {values}, ({total} {gt} {int(cap)}) AS {over} '
        f'FROM (SELECT {sized}.*, pg_catalog.sum({row}) OVER (ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) '
        f'AS {total} FROM ({inner}) AS {sized}) AS {run}'
    )


def _size_guarded(plan: TranslatedQuery, suffix: str) -> str:
    """
    The plan's result statement, its select bounded in bytes on the server: what is sent in its place.

    Both paths are guarded by :func:`byte_guard`, which wraps the select the
    translation layer wrote (``SELECT * FROM cypher(...) AS (c0 agtype, ...)``
    and the caller's ``LIMIT``), unchanged:

    - without ``$params`` the select itself, read through the server-side
      cursor (``DECLARE`` takes the wrapped query as it took the select);
    - with ``$params`` the select of its ``PREPARE``: the rows come from
      ``EXECUTE``, which ``DECLARE`` cannot wrap, so they come on a plain
      cursor, whose whole result libpq holds before the first row is read
      (psycopg2 has no single-row mode). The ``LIMIT`` bounds its rows, the
      guard its bytes; ``$1`` stays where the layer put it.

    The columns are the layer's AS list: ``c0..cN`` for a RETURN, one ``v``
    without. The shape is checked first, failing closed: a select the guard
    does not recognise would be sent with its bytes unbounded, so it is
    never sent.

    Args:
        plan: The translated plan.
        suffix: The random suffix of the guard's internal names.

    Returns:
        The statement to send at ``result_index`` (no ``$params``) or before it (its ``PREPARE``).

    Raises:
        DoorQueryFailure: The select is not the shape the translation layer writes (``query``).
    """
    if plan.prepared_name:
        head = f'PREPARE {plan.prepared_name}(agtype) AS '
        stmt = plan.statements[plan.result_index - 1]
    else:
        head = ''
        stmt = plan.statements[plan.result_index]
    select = stmt[len(head) :]
    columns = [f'c{i}' for i in range(len(plan.columns))] if plan.has_return else ['v']
    as_list = ') AS (' + ', '.join(f'{column} agtype' for column in columns) + ')'
    # The last occurrence is the real one: the Cypher text before it may hold the same characters
    end = select.rfind(as_list) + len(as_list)
    if (
        not columns
        or not stmt.startswith(head)
        or not select.startswith(_SELECT_HEAD)
        or end < len(as_list)
        or not _LIMIT_TAIL.fullmatch(select[end:])
    ):
        raise DoorQueryFailure(KIND_QUERY, GUARD_SHAPE)
    return head + byte_guard(select, columns, suffix, cap=MAX_RESULT_BYTES, text_of=AGTYPE_TEXT)


# ==== The backend ============================================================


class GraphBackend:
    """
    One handle's connection to one Postgres + AGE target.

    The connection opens on the first operation and again after it is lost
    or closed: no transaction outlives a call (C9), so a new connection
    changes nothing a caller can see.
    """

    def __init__(self, target: Target) -> None:
        """
        Bind the handle to its target; nothing is connected yet.

        Args:
            target: The physical database the scope resolved to.

        Raises:
            DoorRefusal: The target is not Postgres (C26).
        """
        if target.dialect != 'postgresql':
            raise DoorRefusal(GRAPH_NEEDS_AGE)
        self.dialect = target.dialect
        self._target = target
        self._conn: Any = None
        # The connection's PostgreSQL gate: every byte its libpq reads is bounded there
        self._gate: Optional[Gate] = None
        # The reply bytes the running operation keeps so far, what its gate's reservation is settled to
        self._kept = 0
        # The running operation's waits in the byte pool's line, every gate of it together
        self._wait_budget = WaitBudget()
        # The largest row the running operation received whole: past DROP_CONNECTION_AFTER_ROW_BYTES its
        # connection is dropped at the operation's end, as libpq's input buffer kept its size
        self._largest = 0
        self._age_version = ''
        # The AGE version warning, and whether a query of this handle has carried it yet
        self._version_warning = ''
        self._query_warned = False
        self._lock = threading.Lock()
        # The running operation: its deadline, and its cancel from another thread (Backend.cancel)
        self._op = Operation(lambda seconds: TIME_OVER.format(seconds=seconds), lambda: DEFAULT_TIMEOUT)

    def __repr__(self) -> str:
        """Name the target by its key, never by its URL."""
        return f'GraphBackend(target={self._target.key!r})'

    @property
    def in_transaction(self) -> bool:
        """Always False: the graph door has no transaction across calls (C9)."""
        return False

    # ---- The Backend protocol -----------------------------------------------

    def call(self, op: str, args: Dict[str, Any], data: Optional[bytes]) -> Tuple[Dict[str, Any], Optional[bytes]]:
        """
        Run one graph operation (``graphs``, ``ensure``, ``query``, ``explain``, ``schema``, ``info``).

        The operation has one deadline, its ``timeout`` (or
        :data:`DEFAULT_TIMEOUT`) from now, across every statement, FETCH and
        COMMIT it sends: each is bounded by the time left
        (:data:`SET_TIME_LEFT`), and none is sent once it is over.

        Args:
            op: The operation, as the command names it after ``gw.graph.``.
            args: Its arguments, camelCase as on the wire.
            data: Not used: no graph operation takes a payload.

        Returns:
            The reply body, and no payload.

        Raises:
            DoorRefusal: An unknown operation, or a database without AGE.
            DoorQueryFailure: The database's failure, by kind; ``timeout`` past the deadline or after :meth:`cancel`.
            ValueError: An argument not of the operation's shape.
        """
        handler = self._OPS.get(op)
        if handler is None:
            raise DoorRefusal(f'the graph door has no operation {op!r}')
        args = args or {}
        with self._lock:
            self._op.start(_op_seconds(args))
            self._kept = 0
            self._largest = 0
            # One budget of pool waits for the call, every gate of it, one opened during it too
            self._wait_budget = WaitBudget()
            self._arm_gate()
            try:
                body = handler(self, args)
                # The reply's bytes stay counted until its frame is written, not to the operation's end
                charge = self._hand_reply()
                return (Reply.of(body, charge) if charge is not None else body), None
            except Exception as exc:
                if self._op.cancelled:
                    raise self._waited(self._op.timeout()) from None
                told = self._waited(exc)
                if told is exc:
                    raise
                raise told from None
            finally:
                # The operation's rows are in its reply or refused: its reservation in the byte pool goes back
                self._release_gate()
                cancelled = self._op.end()
                # A cancelled operation's connection is never used again (Backend.cancel). Nor is one that received
                # a message past DROP_CONNECTION_AFTER_ROW_BYTES, answered, refused or never read: libpq's input
                # buffer kept that size, uncounted, until the connection closes; the graph door has no
                # transaction across calls, so the next operation reconnects as a first one does. The gate's exact
                # count decides (rows past a cut, a flagged batch's, a sample's), the door's own note beside it
                if cancelled or self._received_largest() >= DROP_CONNECTION_AFTER_ROW_BYTES:
                    self._drop_connection()

    def cancel(self) -> None:
        """
        Stop the running operation from another thread (``Backend.cancel``); idempotent, never raises.

        psycopg2's ``cancel`` first; when the operation has not ended within
        :data:`CANCEL_GRACE` seconds, its socket is shut so the blocked call
        returns. The operation answers ``timeout``, and its connection is
        closed: the next operation opens a new one. Nothing happens when no
        operation runs.
        """
        self._op.cancel()

    def close(self) -> None:
        """Close the connection and its gate; idempotent, never raises. No transaction is ever open between calls."""
        try:
            with self._lock:
                conn, self._conn = self._conn, None
                if conn is not None:
                    _rollback_quietly(conn)
                    self._let_go(conn)
        except Exception as caught:
            forget_frames(caught)
            pass

    def _note_received(self, size: int) -> None:
        """Note a row's wire size as it arrives: the largest decides whether the connection is kept."""
        if size > self._largest:
            self._largest = size

    def _received_largest(self) -> int:
        """
        The largest message the connection's libpq received: the gate's exact count, or the door's note when larger.

        The gate counts every message libpq read through it, read or not by
        the door (:func:`~.pg_gate.gate_largest`); the door's own note
        (:meth:`_note_received`) stays a lower bound beside it, and is all
        there is on a connection with no gate.
        """
        return max(self._largest, gate_largest(self._gate))

    def _drop_connection(self) -> None:
        """Close and forget the connection and its gate (after a cancel: its transaction is rolled back with it)."""
        conn, self._conn = self._conn, None
        if conn is not None:
            self._let_go(conn)

    def _let_go(self, conn: Any) -> None:
        """Close a connection an operation may be cancelling (:func:`close_connection`), then its gate: both sides."""
        close_connection(self._op, conn)
        gate, self._gate = self._gate, None
        if gate is not None:
            gate.close()

    # ---- The PostgreSQL gate ----------------------------------------------------

    def _arm_gate(self) -> None:
        """
        Every statement of the running operation is held to the cap, its pool waits to the operation's deadline.

        The operation is the door's call: its pool waits, every statement and
        FETCH of it, on every gate it uses (one opened during it too), share
        one budget of ``RR_DOORS_POOL_WAIT`` seconds, the call's own
        :class:`~.memory.WaitBudget` (``Gate.begin_operation``, ``memory`` rule 3).
        """
        if self._gate is not None:
            begin = getattr(self._gate, 'begin_operation', None)
            if begin is not None:
                begin(self._wait_budget)
            self._gate.arm_default(MAX_RESULT_BYTES, deadline=self._op.deadline())

    def _waited(self, failure: BaseException) -> BaseException:
        """
        The operation's timeout, told as the memory refusal it is when its rows had waited for the byte pool (rule 3).

        A ``timeout`` that is not a memory refusal already, of an operation
        whose waits in the pool's line took at least half its time
        (:func:`~.memory.waits_took_timeout`; the call's budget, or
        its gate's ``Gate.pool_waited``, the longer), names the limit that
        held the wait, the operation's own timeout words after it. One that
        waited less, or never, keeps them exactly: a slow query is not the
        pool's.

        Args:
            failure: What the operation raised, or its timeout.

        Returns:
            ``failure`` itself, or a :class:`PoolWaitFailure` of kind ``timeout``.
        """
        if (
            not isinstance(failure, DoorQueryFailure)
            or isinstance(failure, DoorMemoryFailure)
            or failure.kind != KIND_TIMEOUT
        ):
            return failure
        budget = self._wait_budget
        waited, limit = budget.waited, budget.limit
        if gate_waited(self._gate) > waited:
            waited, limit = gate_waited(self._gate), gate_wait_limit(self._gate)
        if not waits_took_timeout(waited, self._op.seconds):
            return failure
        return PoolWaitFailure(KIND_TIMEOUT, waited_words('graph', limit or LIMIT_POOL, str(self._op.timeout())))

    def _release_gate(self) -> None:
        """The operation is over: its reservation goes back, and the gate's default is the cap again."""
        if self._gate is not None:
            self._gate.release()
            self._gate.arm_default(None)

    def _settle_gate(self, kept: int, *, settle: bool = True) -> None:
        """
        The operation's rows cost ``kept`` so far: its gate's reservation is raised to it, or set down to it.

        Called after each batch of a plan's rows is read and kept, and once a
        plain cursor's whole result is let go. The cost is what the rows hold
        until their reply's frame is written (their bytes and :data:`ROW_OVERHEAD`), so the
        reply is handed that much at the operation's end (:meth:`_hand_reply`).
        What the gate holds short of it is reserved first, waiting in the
        pool's line to the operation's deadline; with enough held, the
        reservation is set down to it (``settle``; not while a plain cursor's
        result is still in libpq). The graph door holds nothing else between
        batches (no parts, no page of its own). Nothing without a gate.

        Args:
            kept: What the rows the operation keeps cost, cumulative from its start.
            settle: Set the reservation down to it when the gate holds more.

        Raises:
            PoolWaitFailure: The rest waited for the byte pool past its bound: ``busy`` before any row of the
                operation was kept, ``timeout`` after (the plan is rolled back either way).
        """
        moved = self._kept > 0
        self._kept = max(self._kept, int(kept))
        gate = self._gate
        if gate is None:
            return
        reserve = getattr(gate, 'reserve', None)
        short = self._kept - int(getattr(gate, 'held', 0) or 0)
        if short > 0 and reserve is not None:
            if not reserve(short, self._op.deadline()):
                raise PoolWaitFailure(
                    KIND_TIMEOUT if moved else KIND_BUSY, memory_words('graph', gate_limit(gate), moved=moved)
                )
            return
        if settle:
            gate.settle(self._kept)

    def _shape_row(self, bound: int, kept: int, cost: int) -> None:
        """
        Hold the most one row's shaping holds before it is decoded, then give back what it does not keep.

        Before (``cost`` 0): ``bound`` (:func:`_shaping_bound`) is reserved,
        waiting in the pool's line to the operation's deadline, before a byte
        of the row is decoded, so the pool counts its objects, its copy and
        its JSON while they exist. After: the reservation is set down by
        what the row did not keep (its reply bytes, ``cost``, stay). The row's
        text and its result's buffers stay on what the gate reserved for them.
        Nothing without a gate.

        A row whose shaping the operation could never hold is refused before
        it is decoded, so its peak never happens: when what the
        operation holds and the bound pass one operation's largest reservation
        (:data:`~.memory.OPERATION_CEILING`, which every party's cap holds),
        or when the pool refuses the bound as past the party's cap, which it
        never grants (the limit it records, ``Gate.memory_limit``, is
        :data:`~.memory.LIMIT_OVERSIZE`). Any other refusal is a wait that ran
        out (busy or timeout).

        Args:
            bound: The most the row's shaping holds.
            kept: What the rows kept before it cost (whether rows of the operation had moved).
            cost: 0 before the row; what it keeps after.

        Raises:
            DoorMemoryFailure: ``overflow``: the row is too large to shape in one reply (:func:`_too_large_to_shape`).
            PoolWaitFailure: The bound waited for the byte pool past its bound: ``busy`` before any row of the
                operation was kept, ``timeout`` after.
        """
        gate = self._gate
        reserve = getattr(gate, 'reserve', None)
        if reserve is None or bound <= 0:
            return
        if not cost:
            # Shaping agtype without the full parse would remove this refusal: the bound then falls to about the text
            before = int(getattr(gate, 'held', 0) or 0)
            if before + bound > OPERATION_CEILING:
                raise _too_large_to_shape()
            moved = self._kept > 0 or kept > 0
            if not reserve(bound, self._op.deadline()):
                limit = gate_limit(gate)
                if limit == LIMIT_OVERSIZE:
                    # The pool will never hold it: a request past the party's cap
                    raise _too_large_to_shape()
                raise PoolWaitFailure(KIND_TIMEOUT if moved else KIND_BUSY, memory_words('graph', limit, moved=moved))
            return
        held = getattr(gate, 'held', None)
        if held is not None:
            gate.settle(max(0, int(held) - bound + cost))

    def _shaped(self, bound: int) -> None:
        """
        Give back what a value nothing of which is kept holds: the shaping bound :meth:`_shape_row` reserved and the
        statement's wire bytes, down to what the operation keeps.

        A schema sample's pairs go to the schema (and its cache, bounded by
        :data:`SCHEMA_CACHE_BYTES`), not to a reply's rows, so an earlier
        label's sample never counts against the next. Nothing without a gate.

        Args:
            bound: What was reserved before the value was decoded.
        """
        gate = self._gate
        if getattr(gate, 'reserve', None) is None or getattr(gate, 'held', None) is None or bound <= 0:
            return
        gate.settle(self._kept)

    def _shape_row_now(self, bound: int, kept: int) -> bool:
        """
        Hold a text writer's step past the old path's bound only when the pool grants it at once; never waits.

        Args:
            bound: The step's bytes.
            kept: What the rows kept before the row cost (unused: nothing waits, so nothing is told as moved).

        Returns:
            True when held (or nothing to hold: no gate); False when the pool did not grant it at once, or the gate
            cannot ask without waiting: the row is shaped the old way.

        Raises:
            DoorMemoryFailure: ``overflow``: what the operation holds and the step pass one operation's largest
                reservation (:func:`_too_large_to_shape`).
        """
        gate = self._gate
        if getattr(gate, 'reserve', None) is None or bound <= 0:
            return True
        if int(getattr(gate, 'held', 0) or 0) + bound > OPERATION_CEILING:
            raise _too_large_to_shape()
        try_reserve = getattr(gate, 'try_reserve', None)
        return try_reserve is not None and bool(try_reserve(bound))

    def _hand_reply(self) -> Optional[Charge]:
        """
        Move what the operation's rows cost from its gate's reservation to its reply, counted until its frame is written.

        The reply outlives the operation (it waits for the
        connection's write lock and is framed and written after it), so its
        bytes stay counted under the same org, person and owner
        (``Gate.hand_over``) until ``DoorsService._write`` gives them back.
        Called before the operation's reservation is released. Nothing with
        no gate or no rows kept; a hand-over that fails leaves the reply
        uncharged, never the operation failed.

        Returns:
            The reply's charge, or None.
        """
        gate = self._gate
        hand_over = getattr(gate, 'hand_over', None)
        if hand_over is None or self._kept <= 0:
            return None
        try:
            return hand_over(self._kept)
        except Exception as exc:  # noqa: BLE001 - the reply goes out; its bytes go back with the reservation
            forget_frames(exc)
            _log.debug('graph door: handing a reply its bytes failed (%s)', type(exc).__name__)
            return None

    def _check_gate(self) -> None:
        """
        Refuse a statement whose rows the gate NULLed, before any is read.

        Raises:
            DoorQueryFailure: ``overflow`` in the door's own words past the budget; ``busy`` or ``timeout`` for a
                pool wait, by whether rows of the operation had moved (kept bytes, or the gate's own count).
        """
        gate_check(self._gate, _over_bytes, door='graph', moved=self._kept > 0)

    def _fetch(self, fetchmany: Callable[[int], List[Tuple[Any, ...]]], count: int) -> List[Tuple[Any, ...]]:
        """A server-side cursor's FETCH, its gate's flag checked before a row of it is read."""
        rows = fetchmany(count)
        self._check_gate()
        return rows

    # ---- Statements bounded by the operation's time left ----------------------

    def _bound(self, cur: Any, *, commit: bool = False) -> None:
        """
        Bound the next statement on ``cur``'s connection by the operation's time left.

        When it opens the transaction (:func:`opens_transaction`) the same
        message resets the session's settings before the bound
        (:func:`opening_reset`) and clears its objects after it
        (:data:`SESSION_CLEAR`); with ``commit``, the clear follows the
        bound before the COMMIT (:func:`commits_cleared`). Never before a
        FETCH: the clear would close the cursor being read.

        Args:
            cur: A plain cursor of the operation's connection.
            commit: The next statement is the operation's COMMIT.

        Raises:
            DoorQueryFailure: The operation's time is over or it was cancelled (``timeout``); nothing is sent.
        """
        conn = getattr(cur, 'connection', None)
        if opens_transaction(conn):
            text = f'{opening_reset(conn)}; {SET_TIME_LEFT}; {SESSION_CLEAR}'
        elif commit and commits_cleared(conn):
            text = f'{SET_TIME_LEFT}; {SESSION_CLEAR}'
        else:
            text = SET_TIME_LEFT
        cur.execute(text, (self._op.left_ms(),))

    def _read_only(self, cur: Any) -> None:
        """
        Open the operation's READ ONLY transaction: ``SET TRANSACTION READ ONLY``, its first statement.

        When it opens the transaction, the same message resets the session's
        settings (:func:`opening_reset`), bounds what follows by the
        operation's time left and clears the session's objects
        (:data:`SESSION_CLEAR`): no round trip more. PostgreSQL allows
        each of these in a READ ONLY transaction.

        Args:
            cur: A plain cursor of the operation's connection.

        Raises:
            DoorQueryFailure: The operation's time is over or it was cancelled (``timeout``); nothing is sent.
        """
        conn = getattr(cur, 'connection', None)
        if opens_transaction(conn):
            bound = BOUND_PREFIX.format(ms=self._op.left_ms())
            cur.execute(f'SET TRANSACTION READ ONLY; {opening_reset(conn)}; {bound}{SESSION_CLEAR}')
        else:
            cur.execute('SET TRANSACTION READ ONLY')

    def _send(self, cur: Any, statement: Any, binds: Any = None) -> None:
        """
        Send one statement after the bound of the operation's time left, in the same round trip (:data:`BOUND_PREFIX`).

        A statement that opens the transaction (:func:`opens_transaction`)
        has the session's settings reset before its bound
        (:func:`opening_reset`) and its objects cleared between its bound and
        itself (:data:`SESSION_CLEAR`), in the same message.

        Args:
            cur: A plain cursor of the operation's connection.
            statement: The statement: text, or a psycopg2 ``sql`` composition.
            binds: Its bind values.

        Raises:
            DoorQueryFailure: The operation's time is over or it was cancelled (``timeout``); nothing is sent.
                Its rows passed the gate's budget (``overflow``) or waited for the byte pool past the deadline
                (``timeout``).
        """
        prefix = BOUND_PREFIX.format(ms=self._op.left_ms())
        conn = getattr(cur, 'connection', None)
        if opens_transaction(conn):
            prefix = f'{opening_reset(conn)}; {prefix}{SESSION_CLEAR}; '
        if isinstance(statement, str):
            cur.execute(prefix + statement, binds)
        else:
            from psycopg2 import sql

            cur.execute(sql.SQL(prefix) + statement, binds)
        # A plain cursor holds the statement's whole result now: its flag is read before any row
        self._check_gate()

    @staticmethod
    def _cleanup(cur: Any, statement: str) -> None:
        """Send a statement that frees what a failed plan leaves, under a bound of its own, past the deadline too."""
        cur.execute(BOUND_PREFIX.format(ms=CLEANUP_TIMEOUT_MS) + statement)

    # ---- The connection -----------------------------------------------------

    def _connection(self) -> Any:
        """
        Return the open connection, connecting and checking for AGE when there is none.

        Raises:
            DoorConnectFailure: The target cannot be reached or logged in to, in
                :data:`CONNECT_FAILED` (no driver message: a connect error names
                the host and the user); the listener drops the target's cached DSN.
                A DSN parameter the gate refuses keeps its own words (``GateRefusal``).
            DoorRefusal: The database has no AGE.
        """
        conn = self._conn
        if conn is not None and not conn.closed:
            return conn
        self._conn = None
        if self._gate is not None:
            self._gate.close()
            self._gate = None

        # Step 1: a bounded connect through the PostgreSQL gate, so an unreachable pooler fails fast and no
        # byte reaches libpq unbounded; libpq's own timeout covers the gate's whole login
        gate: Optional[Gate] = None
        try:
            gate = _open_gate(
                libpq_url(self._target.url),
                connect_timeout=CONNECT_TIMEOUT,
                party=self._target.org_id,
                person=self._target.person,
                owner=self._target.owner,
            )
            conn = _driver_connect(None, connect_timeout=libpq_timeout(gate), **gate.libpq_params())
        except GateRefusal:
            raise
        except Exception as e:
            if gate is not None:
                gate.close()
            _log.warning('graph door: cannot connect to target %s (%s)', self._target.key, type(e).__name__)
            raise DoorConnectFailure(CONNECT_FAILED) from None
        self._gate = gate
        # Every operation is one explicit transaction: READ ONLY and SET LOCAL hold only inside one
        conn.autocommit = False
        # What a cancel reaches from another thread: the gate's CancelRequest with the database's own key, then
        # the socket shut and the gate severed, both sides (Backend.cancel)
        self._op.attach(gate.cancel, lambda: sever(conn, gate))
        self._arm_gate()

        # Step 2: AGE present, and the version its Cypher rules are chosen by
        try:
            with conn.cursor() as cur:
                self._send(cur, f"SELECT extversion FROM pg_catalog.pg_extension WHERE extname {_op('=')} 'age'")
                row = cur.fetchone()
                self._bound(cur, commit=True)
            conn.commit()
        except Exception as e:
            self._let_go(conn)
            raise _failure(e) from None
        if row is None:
            self._let_go(conn)
            raise DoorRefusal(NO_AGE_EXTENSION)
        self._age_version = str(row[0])
        self._version_warning = ''
        if self._age_version not in CAPABILITY_TABLES:
            self._version_warning = AGE_VERSION_WARNING.format(version=self._age_version, default=DEFAULT_AGE_VERSION)
            _log.warning('graph door: %s', self._version_warning)
        self._conn = conn
        return conn

    def _roll_back(self, conn: Any) -> None:
        """Roll back the open transaction, and forget the connection when it has closed under it."""
        _rollback_quietly(conn)
        if conn.closed:
            self._let_go(conn)
            self._conn = None

    def _translate(
        self,
        cypher: str,
        *,
        graph: str,
        timeout_ms: int,
        mode: TranslateMode = TranslateMode.SAFE,
        params: Optional[Dict[str, Any]] = None,
        limit: Optional[int] = None,
    ) -> TranslatedQuery:
        """
        Translate Cypher for ``graph``, with ``timeout_ms`` as the plan's statement timeout.

        Raises:
            DoorQueryFailure: The layer refused the text (``query``, its own message).
        """
        try:
            return translate(
                cypher,
                params=params,
                limit=limit,
                mode=mode,
                graph_name=graph,
                age_version=self._age_version or DEFAULT_AGE_VERSION,
                firewall=FirewallConfig(statement_timeout_ms=timeout_ms),
            )
        except AgeTranslationError as e:
            raise DoorQueryFailure(KIND_QUERY, str(e)) from None

    def _catalog(self, statement: Any, binds: Tuple[Any, ...] = ()) -> List[Tuple[Any, ...]]:
        """
        Run one of the door's own catalog statements in a READ ONLY transaction of its own.

        The statement and the COMMIT are bounded by the operation's time left.

        Args:
            statement: The statement (text, or a psycopg2 ``sql`` composition).
            binds: Its bind values.

        Returns:
            Every row.
        """
        conn = self._connection()
        try:
            with conn.cursor() as cur:
                self._read_only(cur)
                self._send(cur, statement, binds or None)
                rows = cur.fetchall()
                self._bound(cur, commit=True)
            conn.commit()
        except BaseException as e:
            self._roll_back(conn)
            if isinstance(e, Exception):
                raise _failure(e) from None
            raise
        return rows

    def _run_plan(
        self, plan: TranslatedQuery, max_rows: int, *, overflow: bool = True, raw: bool = True
    ) -> Tuple[List[Any], bool]:
        """
        Run one translated plan in its own transaction and return its rows, decoded and encoded.

        The plan's READ ONLY flag becomes ``SET TRANSACTION READ ONLY``, the
        transaction's first statement (psycopg2 has opened it). The result
        select is bounded in bytes on the server on both paths
        (:func:`_size_guarded`): the server sends at most
        :data:`MAX_RESULT_BYTES` of values, then rows of NULLs flagged over;
        the first flagged row is refused, and the named cursor is
        closed at once (its ``finally``), before the rollback, so the server
        reads no further than the fetch that held it. Without ``$params`` it runs through a
        server-side (named) cursor, so its rows come as they are fetched, and
        the fetching stops at ``max_rows`` + 1 rows or at the row that passes
        the byte cap: a write is never read further than its cap tells. A
        plan with ``$params`` gets its rows from ``EXECUTE``, which
        ``DECLARE`` cannot take: it reads through the plain cursor, whose
        whole result libpq holds before the first row is read; its rows are
        bounded by the ``LIMIT`` the caller translated it with, and its bytes
        by the guard on its PREPARE. Both caps are checked before the commit,
        so a write over either is rolled back, not half-reported: a write read
        only to its cap + 1 rows is stopped part way only when it is over the
        cap, and then nothing of it is kept.

        Every statement, each FETCH and the COMMIT are bounded by the
        operation's time left (:meth:`_bound`), so the plan's own ``SET LOCAL
        statement_timeout`` bounds nothing after it; nothing is sent once the
        time is over, but the frees of a prepared statement
        (:meth:`_cleanup`). The SAVEPOINT between the PREPARE and its EXECUTE
        is sent unbounded, so the deadline can fall only where the prepared
        statement is freed after it.

        Args:
            plan: The statements to run, in order.
            max_rows: Rows the result may hold.
            overflow: True (a write): a result past ``max_rows`` fails before
                the commit. False (a read): at most ``max_rows`` rows are
                returned, the rest cut, and the second value says so.

        Returns:
            The rows as ``{column: value}``, through ``encode_rows``, and
            whether the result was cut at ``max_rows`` (always False for a write).

        Raises:
            DoorQueryFailure: Over the row cap or the size cap (``overflow``),
                over the timeout (``timeout``), or the database's failure (``query``).
        """
        statements = list(plan.statements)
        # Before the connection is touched: a plan the guard cannot bound is never sent
        guarded_at = plan.result_index - 1 if plan.prepared_name else plan.result_index
        statements[guarded_at] = _size_guarded(plan, _guard_suffix())
        conn = self._connection()
        rows: List[Dict[str, Any]] = []
        more = False
        deallocate = f'DEALLOCATE {plan.prepared_name}' if plan.prepared_name else None
        # What the rows kept cost: reserved as they are kept, and settled down to after each FETCH's batch,
        # or, for a plain cursor (libpq holds its whole result while its rows are decoded), only once that result is
        # let go; both before the commit, so a reply the pool cannot hold is refused with nothing committed
        base = self._kept
        held = [0]

        def note(cost: int) -> None:
            held[0] = cost
            self._settle_gate(base + cost, settle=False)

        try:
            with conn.cursor() as cur:
                if plan.read_only:
                    self._read_only(cur)
                for i, (stmt, binds) in enumerate(zip(statements, plan.binds)):
                    if i != plan.result_index:
                        if stmt == deallocate:
                            # Freed whatever the time left: a prepared statement survives the ROLLBACK
                            self._cleanup(cur, stmt)
                        else:
                            self._send(cur, stmt, binds or None)
                    elif plan.prepared_name:
                        self._execute_prepared(cur, plan.prepared_name, stmt, binds)
                        if cur.description is not None:
                            try:
                                # libpq holds the whole result already: no FETCH to bound, the decoding timed
                                rows, more = _collect_rows(
                                    cur.fetchmany,
                                    plan,
                                    max_rows,
                                    check=self._op.check,
                                    kept=note,
                                    shaping=self._shape_row,
                                    shaping_now=self._shape_row_now,
                                    raw=raw,
                                    on_received=self._note_received,
                                )
                            except Exception:
                                # A cap, the time or a row that would not decode
                                # refused the rows before the plan's own DEALLOCATE: free it here, as a failed
                                # EXECUTE does, since a prepared statement survives the ROLLBACK
                                self._cleanup(cur, deallocate)
                                raise
                    else:
                        named = conn.cursor(name=_ROWS_CURSOR)
                        try:
                            self._bound(cur)
                            named.execute(stmt, binds or None)
                            rows, more = _collect_rows(
                                lambda count: self._fetch(named.fetchmany, count),
                                plan,
                                max_rows,
                                before_fetch=lambda: self._bound(cur),
                                check=self._op.check,
                                kept=lambda cost: self._settle_gate(base + cost),
                                shaping=self._shape_row,
                                shaping_now=self._shape_row_now,
                                raw=raw,
                                on_received=self._note_received,
                            )
                        finally:
                            # Its CLOSE before the commit; a failed transaction's own error is the one raised
                            _close_quietly(named)
                if overflow and more:
                    raise DoorQueryFailure(
                        KIND_OVERFLOW, f'the query returned more than {max_rows} rows; nothing was committed'
                    )
                self._bound(cur, commit=True)
            # The plain cursor is closed, its result let go: the reservation down to the rows kept
            self._settle_gate(base + held[0])
            conn.commit()
        except BaseException as e:
            self._roll_back(conn)
            if isinstance(e, Exception):
                raise _failure(e) from None
            raise
        return rows, more

    def _execute_prepared(self, cur: Any, name: str, stmt: str, binds: Tuple[Any, ...]) -> None:
        """
        Run a plan's EXECUTE, bounded by the time left, freeing its prepared statement if it fails.

        A prepared statement is a session object that survives ROLLBACK, and
        the plan's own DEALLOCATE never runs after a failed EXECUTE. It is
        freed here, inside the same transaction: under a transaction pooler
        the next transaction may run on another backend. A deadline that
        passed before the EXECUTE frees it the same way.

        Args:
            cur: The open cursor, inside the plan's transaction.
            name: The prepared statement's name (the emitter's).
            stmt: The ``EXECUTE`` statement.
            binds: Its bind values.
        """
        cur.execute('SAVEPOINT rr_age_execute')
        try:
            self._send(cur, stmt, binds or None)
        except Exception:
            cur.execute('ROLLBACK TO SAVEPOINT rr_age_execute')
            self._cleanup(cur, f'DEALLOCATE {name}')
            raise

    # ---- Operations ---------------------------------------------------------

    def _op_graphs(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """``graphs {}`` -> ``{graphs: [name]}``, in name order."""
        rows = self._catalog('SELECT name FROM ag_catalog.ag_graph ORDER BY name')
        return {'graphs': [str(row[0]) for row in rows]}

    def _op_ensure(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``ensure {graph}`` -> ``{created}``: create the graph unless it exists.

        Two handles ensuring one graph at once both see it missing; the second
        create fails as a duplicate, which is answered ``created: false`` once
        the graph is seen to exist.
        """
        graph = _graph_arg(args, required=True)
        conn = self._connection()
        created = False
        try:
            with conn.cursor() as cur:
                # AGE's create_graph builds its label tables with an operator class only ag_catalog names
                # (graphid_ops): on the default search_path it fails 42704. The plans set the path the same way
                # (emit.py), for this transaction only (live, AGE 1.8.0)
                self._send(cur, 'SET LOCAL search_path = ag_catalog,"$user",public')
                self._send(cur, f'SELECT 1 FROM ag_catalog.ag_graph WHERE name {_op("=")} %s', (graph,))
                if cur.fetchone() is None:
                    self._send(cur, 'SELECT ag_catalog.create_graph(%s)', (graph,))
                    created = True
                self._bound(cur, commit=True)
            conn.commit()
        except BaseException as e:
            self._roll_back(conn)
            if not isinstance(e, Exception):
                raise
            if getattr(e, 'pgcode', None) == _PG_DUPLICATE_SCHEMA and self._graph_exists(graph):
                return {'created': False}
            raise _failure(e) from None
        if created:
            SCHEMAS.drop((self._target.key, graph))
        return {'created': created}

    def _op_query(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``query {cypher, params, graph, readOnly, maxRows, timeout}`` -> ``{columns, rows, more}``.

        A read-only query is translated in the safe mode with an outer limit
        of ``maxRows`` + 1 and returns at most ``maxRows`` rows, as
        ``rocketride_graph``'s read path cut them; ``more`` says whether a row
        past ``maxRows`` was there, so the node asks for its cap
        and reads the flag instead of asking for one row more. A write runs
        in the raw mode and fails over ``maxRows`` before its commit, as the
        node's write path did (``more`` is then always false). A write is
        read through the server-side cursor to ``maxRows`` + 1 rows at most;
        one with ``$params`` (no cursor) gets the outer limit ``maxRows`` + 1
        instead, which cuts only a write that fails anyway. Either path's
        bytes are bounded on the server (:func:`_size_guarded`), and either is
        one transaction.

        The first query of the handle carries ``warnings: [text]`` when the
        database's AGE version has no Cypher rules of its own.
        """
        cypher = _cypher_arg(args)
        graph = _graph_arg(args)
        read_only = _bool_arg(args, 'readOnly', True)
        max_rows = _max_rows_arg(args)
        timeout_ms = _timeout_ms_arg(args)
        params = _params_arg(args)

        # The AGE version picks the Cypher rules, so connect before translating
        self._connection()
        plan = self._translate(
            cypher,
            graph=graph,
            timeout_ms=timeout_ms,
            mode=TranslateMode.SAFE if read_only else TranslateMode.RAW,
            params=params,
            limit=max_rows + 1 if read_only or params else None,
        )
        rows, more = self._run_plan(plan, max_rows, overflow=not read_only)

        # A write may have changed the labels or their properties
        if not read_only:
            SCHEMAS.drop((self._target.key, graph))
        body: Dict[str, Any] = {'columns': list(plan.columns), 'rows': rows, 'more': more}
        if self._version_warning and not self._query_warned:
            body['warnings'] = [self._version_warning]
            self._query_warned = True
        return body

    def _op_explain(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``explain {cypher, graph}`` -> ``{valid, error}``: EXPLAIN the translated statement, run nothing.

        The transaction is READ ONLY and always rolled back. A translation
        error or a database error is an answer (``valid: false``), never a
        failure, so the caller's repair loop reads the reason.
        """
        cypher = _cypher_arg(args)
        graph = _graph_arg(args)
        conn = self._connection()
        try:
            plan = translate(
                cypher,
                mode=TranslateMode.SAFE,
                graph_name=graph,
                age_version=self._age_version or DEFAULT_AGE_VERSION,
                firewall=FirewallConfig(statement_timeout_ms=DEFAULT_TIMEOUT_MS),
            )
        except AgeTranslationError as e:
            return {'valid': False, 'error': str(e)}

        valid, error = True, None
        try:
            with conn.cursor() as cur:
                self._read_only(cur)
                for i, (stmt, binds) in enumerate(zip(plan.statements, plan.binds)):
                    if i == plan.result_index:
                        self._send(cur, 'EXPLAIN ' + stmt, binds or None)
                        break
                    self._send(cur, stmt, binds or None)
        except DoorQueryFailure:
            # The operation's time is over: a failure, never an answer about the Cypher
            self._roll_back(conn)
            raise
        except Exception as e:
            forget_frames(e)
            valid, error = False, format_db_error(e)
        self._roll_back(conn)
        return {'valid': valid, 'error': error}

    def _op_schema(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``schema {graph, refresh}`` -> ``{nodes, edges}``, from the cache when it is fresh.

        ``nodes`` maps a vertex label to its sampled ``[property, type]``
        pairs; ``edges`` lists ``{type, start, end}``, one sampled edge per
        edge label: ``_reflect_schema``'s ``relationships`` under the
        interface's name. A missing graph is a failure and is not cached: it
        may be created before the next call.

        A label whose pairs were cut (:data:`SCHEMA_PROPERTY_LIMIT`,
        :data:`SCHEMA_PAIR_LIMIT`, :data:`SCHEMA_KEY_CHARS`) is told as a
        query's cut rows are: ``more`` is true, and ``propertyCounts`` maps
        each such label to the number of properties its sample had. Labels
        left out by :data:`SCHEMA_LABEL_LIMIT` (vertex labels) or
        :data:`SCHEMA_REL_LIMIT` (edge labels) are told the same way:
        ``more`` is true, and ``labelCounts`` holds the graph's full number
        of vertex labels (``nodes``) and of edge labels (``edges``), each
        only when that kind was cut. So a caller never takes a partial
        schema for the whole. None of these keys is there when nothing was
        cut.
        """
        graph = _graph_arg(args)
        key = (self._target.key, graph)
        if _bool_arg(args, 'refresh', False):
            SCHEMAS.drop(key)
        else:
            cached = SCHEMAS.get(key)
            if cached is not None:
                return cached

        if not self._graph_exists(graph):
            raise DoorQueryFailure(KIND_QUERY, f'the graph {graph!r} does not exist; create it with ensure({graph!r})')
        schema = self._reflect_schema(graph)
        if schema.pop(_UNREFLECTED, False):
            return schema
        SCHEMAS.put(key, schema)
        return schema

    def _op_info(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``info {}`` -> ``{engine: 'age', version}``, plus ``warnings: [text]`` when the version has no rules of its own.

        The warning is the one ``rocketride_graph`` gave the pipeline at its
        connect, answered on every ``info`` while it holds.
        """
        self._connection()
        body: Dict[str, Any] = {'engine': 'age', 'version': self._age_version}
        if self._version_warning:
            body['warnings'] = [self._version_warning]
        return body

    _OPS: Dict[str, Callable[['GraphBackend', Dict[str, Any]], Dict[str, Any]]] = {
        'graphs': _op_graphs,
        'ensure': _op_ensure,
        'query': _op_query,
        'explain': _op_explain,
        'schema': _op_schema,
        'info': _op_info,
    }

    # ---- Schema reflection: the AGE catalog and bounded sampling --------------

    def _graph_exists(self, graph: str) -> bool:
        """Return whether the database has an AGE graph called ``graph``."""
        return bool(self._catalog(f'SELECT 1 FROM ag_catalog.ag_graph WHERE name {_op("=")} %s', (graph,)))

    def _reflect_schema(self, graph: str) -> Dict[str, Any]:
        """
        Labels of ``graph`` from ``ag_catalog.ag_label``; property types and edge endpoints by sampling.

        Best effort, as ``rocketride_graph`` reflected: a label listing that
        fails is logged and gives an empty schema, which is not cached
        (:data:`_UNREFLECTED`); a sample that fails leaves its entry empty.
        A failure once the operation's time is over (or it was cancelled) is
        the operation's ``timeout``, never an empty entry: a schema cut short
        by the clock is not answered, nor cached, as if whole.
        """
        try:
            # NOT LIKE is the !~~ operator, so it is written as one, in pg_catalog. The join's = is left as
            # it was: no AGE definition in this repository confirms both columns' types for a qualified operator
            labels = self._catalog(
                'SELECT l.name, l.kind FROM ag_catalog.ag_label l '
                'JOIN ag_catalog.ag_graph g ON l.graph = g.graphid '
                f"WHERE (g.name {_op('=')} %s) AND (l.name {_op('!~~')} '\\_ag\\_%%')",
                (graph,),
            )
        except Exception as e:  # noqa: BLE001 - best effort, as the node's reflection was
            forget_frames(e)
            self._raise_when_over(e)
            _log.warning('graph door: cannot list the labels of graph %r: %s', graph, _failure(e))
            return {'nodes': {}, 'edges': [], _UNREFLECTED: True}
        all_vertex_labels = [str(name) for name, kind in labels if kind == 'v']
        all_edge_labels = [str(name) for name, kind in labels if kind == 'e']
        vertex_labels = all_vertex_labels[:SCHEMA_LABEL_LIMIT]
        edge_labels = all_edge_labels[:SCHEMA_REL_LIMIT]

        schema: Dict[str, Any] = {'nodes': {}, 'edges': []}
        # Labels the caps left out keep their full count here, as a cut label's properties do
        label_counts: Dict[str, int] = {}
        if len(all_vertex_labels) > len(vertex_labels):
            label_counts['nodes'] = len(all_vertex_labels)
        if len(all_edge_labels) > len(edge_labels):
            label_counts['edges'] = len(all_edge_labels)
        # A label whose pairs were cut keeps its full count here: the reply says it is cut, as a query's does
        counts: Dict[str, int] = {}
        room = SCHEMA_PAIR_LIMIT
        for label in vertex_labels:
            pairs, total = self._sample_properties(graph, label, room)
            schema['nodes'][label] = pairs
            room -= len(pairs)
            if total > len(pairs):
                counts[label] = total
        for etype in edge_labels:
            start, end = self._sample_edge_endpoints(graph, etype)
            schema['edges'].append({'type': etype, 'start': start, 'end': end})
        if counts or label_counts:
            schema['more'] = True
        if counts:
            schema['propertyCounts'] = counts
        if label_counts:
            schema['labelCounts'] = label_counts
        return schema

    def _sample_properties(self, graph: str, label: str, room: int) -> Tuple[List[List[str]], int]:
        """
        One-row property sample from the label's backing table, as ``[property, type]`` pairs, and how many it had.

        The sample is one vertex's properties map, which a tenant may make as
        large as a row holds. Before its text is decoded, the most its
        decoding holds (:func:`_shaping_bound`) is reserved through the
        operation's gate, so a sample the operation could never hold is
        refused in memory words before a byte of it is decoded; the decode is
        held to the operation's time, and what was reserved goes back once
        the pairs are built. At most :data:`SCHEMA_PROPERTY_LIMIT` pairs are
        listed, and ``room`` of the schema's :data:`SCHEMA_PAIR_LIMIT` left; a
        property whose name is over :data:`SCHEMA_KEY_CHARS` characters is not
        listed. The count returned is every property the sample had.

        Args:
            graph: The graph.
            label: The vertex label.
            room: Pairs the schema may still list.

        Returns:
            The pairs listed, and the sample's number of properties (more than the pairs when it was cut).

        Raises:
            DoorMemoryFailure: The sample's decoding cannot be held (``overflow``, or a pool wait's ``busy``/``timeout``).
        """
        from psycopg2 import sql

        try:
            rows = self._catalog(sql.SQL('SELECT properties FROM {} LIMIT 1').format(sql.Identifier(graph, label)))
            text = rows[0][0] if rows else None
            del rows
            bound = _shaping_bound([text])
            self._shape_row(bound, self._kept, 0)
            try:
                properties = decode_agtype(text, check=self._op.check)
                del text
                if not isinstance(properties, dict):
                    return [], 0
                limit = max(0, min(SCHEMA_PROPERTY_LIMIT, room))
                pairs: List[List[str]] = []
                for key, value in properties.items():
                    if len(pairs) >= limit:
                        break
                    if len(key) <= SCHEMA_KEY_CHARS:
                        pairs.append([key, type(value).__name__])
                return pairs, len(properties)
            finally:
                self._shaped(bound)
        except DoorMemoryFailure:
            # Not a sample that failed but one the operation cannot hold: refused, never answered as an empty entry
            raise
        except Exception as e:
            forget_frames(e)
            self._raise_when_over(e)
            _log.warning('graph door: cannot sample label %r of graph %r: %s', label, graph, _failure(e))
            return [], 0

    def _sample_edge_endpoints(self, graph: str, etype: str) -> Tuple[str, str]:
        """Start and end labels of one sampled edge of type ``etype`` in ``graph``."""
        # The one Cypher text the door assembles itself, so the label is held
        # to the identifier rule graph names follow: AGE allows backtick-quoted
        # labels of any characters, and those are never spliced into a query.
        if not VALID_GRAPH_NAME.fullmatch(etype or ''):
            _log.warning('graph door: skipping the edge sample of a non-identifier label in graph %r', graph)
            return '', ''
        try:
            plan = self._translate(
                f'MATCH (a)-[r:{etype}]->(b) RETURN label(a) AS s, label(b) AS e',
                graph=graph,
                timeout_ms=DEFAULT_TIMEOUT_MS,
                limit=1,
            )
            rows, _ = self._run_plan(plan, 1, overflow=False, raw=False)
        except Exception as e:
            forget_frames(e)
            self._raise_when_over(e)
            _log.warning('graph door: cannot sample edge %r of graph %r: %s', etype, graph, _failure(e))
            return '', ''
        if not rows:
            return '', ''
        row = rows[0]
        return str(row.get('s') or ''), str(row.get('e') or '')

    def _raise_when_over(self, exc: Exception) -> None:
        """
        Pass a reflection's failure on when the operation's time is over or it was cancelled.

        Raises:
            DoorQueryFailure: ``exc`` as the listener answers it (``timeout`` past the deadline).
        """
        if self._op.expired():
            raise _failure(exc) from None


__all__ = [
    'AGE_VERSION_WARNING',
    'AGTYPE_TEXT',
    'BOUND_PREFIX',
    'CANCEL_GRACE',
    'CLEANUP_TIMEOUT_MS',
    'CONNECT_FAILED',
    'CONNECT_TIMEOUT',
    'DEFAULT_GRAPH',
    'FETCH_BATCH',
    'FETCH_ROW_THRESHOLD',
    'GUARD_SHAPE',
    'DEFAULT_MAX_ROWS',
    'DEFAULT_TIMEOUT',
    'DEFAULT_TIMEOUT_MS',
    'GRAPH_NEEDS_AGE',
    'NO_AGE_EXTENSION',
    'SCHEMAS',
    'SCHEMA_CACHE_BYTES',
    'SCHEMA_CACHE_LIMIT',
    'SCHEMA_KEY_CHARS',
    'SCHEMA_LABEL_LIMIT',
    'SCHEMA_PAIR_LIMIT',
    'SCHEMA_PROPERTY_LIMIT',
    'SCHEMA_REL_LIMIT',
    'SCHEMA_TTL',
    'SET_TIME_LEFT',
    'TIME_OVER',
    'GraphBackend',
    'Operation',
    'PoolWaitFailure',
    'byte_guard',
    'close_connection',
    'commits_cleared',
    'gate_check',
    'libpq_url',
    'opening_reset',
    'opens_transaction',
    'sever',
    'shut_socket',
]
