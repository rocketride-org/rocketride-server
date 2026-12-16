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
The vector door's backend: what a node's ``self.vector`` reaches (R7, plan Appendix K §7.1, §7.7).

A collection is a table in the owner's one database (§7.3), named after the
collection, with the layout ``rocketride_vector`` has always written (C10): the
same columns, the same HNSW index and the same setup record, the control row
(objectId ``schema``, isDeleted, the collection's vector size and model name)
that ``DocumentStoreBase.createCollection`` writes. A collection a node built
before the door is read by the door unchanged, and the other way round.

Two dialects, one surface (:class:`VectorBackend`):

- ``postgresql`` (SaaS, and OSS with a broker): pgvector, with the statements
  moved from ``rocketride_vector.py`` and ``pgvector_store.py`` unchanged
  (:data:`PG_SQL`). One psycopg2 connection per handle; each operation is its
  own transaction, committed on success and rolled back on failure, so the
  transaction-mode pooler never holds a slot between operations. The first
  message of each transaction resets the session's settings and clears its
  objects, and the bound before its COMMIT clears them too
  (:class:`_BoundedCursor`), so neither a search_path nor a temporary table
  another client of the server connection left ever points a collection's
  name elsewhere: no round trip more.
- ``sqlite`` (OSS without a broker, C25): the owner's SQLite file, the one the
  database door opens. A collection is a table with the same columns, the
  embedding a little-endian float32 blob. ``search`` ranks the filtered rows
  with numpy in this process, as Postgres scores them, and refuses a collection
  above :data:`SQLITE_MAX_CHUNKS` chunks.

The operations and their wire shapes are listed on :class:`VectorBackend`. An
embedding travels as base64 of little-endian float32 both ways
(:func:`encode_embedding`, :func:`decode_embedding`). A returned row is the
whole stored row, its keys named as ``rocketride_vector``'s rows named them.

A collection name is never interpolated unchecked: it must match
:data:`VALID_COLLECTION`, the rule ``rocketride_vector`` validates its
``collection`` with. Every value is a bound parameter.

Every operation has one deadline: :data:`MAX_VECTOR_TIMEOUT`
from its start, across every statement, FETCH and COMMIT it sends, each sent
after ``SET LOCAL statement_timeout`` of the time left (SQLite: the progress
handler). ``cancel`` (``Backend.cancel``) stops it from another thread.

Every read's bytes are bounded. On Postgres each read is
wrapped on the server (``byte_guard``, :meth:`_PgStore.stream`): it sends
only the columns the reply uses, at most ``MAX_RESULT_BYTES`` of their
values, and from the row that passes the cap on NULLs and a flag; the
reader refuses the first flagged row and closes the cursor at once, so no
fetch holds more values whatever the rows' sizes. SQLite steps
one row at a time and holds no value past :data:`SQLITE_MAX_LENGTH`.

Postgres's connection also goes through the doors' PostgreSQL gate
(:mod:`.pg_gate`), which bounds every message libpq reads, whatever the
statement: each statement is held to the cap, a statement whose rows the
gate NULLed is refused as an overflow before a row is read, and the
operation's reservation in the byte pool goes back when it ends. A cancel
is the gate's CancelRequest, then the socket shut and the gate severed.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import secrets
import sqlite3
import threading
import time
from collections import OrderedDict
from contextlib import closing, contextmanager
from typing import Any, Callable, Dict, Iterator, List, NamedTuple, Optional, Sequence, Tuple

import numpy as np
from pydantic import ValidationError

from ai.common.database.statements import SESSION_CLEAR, _op
from ai.common.schema import DocFilter
from ai.common.store import CONTROL_OBJECT_ID
from ai.common.store.pgvector_store import MIN_SIMILARITY_SCORE

from . import sqlite_guard
from .backend import (
    forget_frames,
    KIND_ABORTED,
    KIND_ABORTED_COMMIT,
    KIND_LOST,
    KIND_NO_TRANSACTION,
    KIND_NOT_COMMITTED,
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
    DoorTargetMissing,
    Target,
    retained_buffer,
    sqlite_probe_uri,
    wire_length,
)

# A reply's bytes counted until its frame is written
from .charge import CHARGE_VECTOR, Charge, Reply

# The per-binding transaction slots (C13) are the database door's own count, so a target's vector and database
# transactions together stay within MAX_OPEN_TRANSACTIONS.
from .database import _give_slot, take_transaction_slot

# The server-side byte guard every PostgreSQL read is wrapped in: the graph door's, one implementation;
# and the graph door's operation clock and cancel (Backend.cancel), one implementation for both doors; and its
# check of the PostgreSQL gate's flag and its sever, the gate ended with the socket; and when a message
# carries the pooled session's clear, one rule for both doors
from .graph import (
    BOUND_PREFIX,
    Operation,
    PoolWaitFailure,
    byte_guard,
    close_connection,
    commits_cleared,
    gate_check,
    opening_reset,
    opens_transaction,
    sever,
    shut_socket,
)
from .memory import LIMIT_POOL, WaitBudget, gate_limit, gate_wait_limit, gate_waited, waits_took_timeout
from .pg_gate import Gate, GateRefusal, gate_largest, libpq_timeout, memory_words, open_gate, waited_words

#: How a vector connection opens its PostgreSQL gate: by a module name, so a test can stand one in.
_open_gate = open_gate

# ==== Names and limits =======================================================

#: A collection name: an unquoted PostgreSQL identifier, as ``rocketride_vector``'s
#: ``IValidator.VALID_TABLE`` has it (letters, digits, underscores; at most 63).
VALID_COLLECTION = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,62}$')

#: The longest a vector operation may run, in seconds: one deadline across every statement, FETCH and COMMIT it
#: sends (each bounded by the time left). The door's statement ceiling, as the graph door's MAX_GRAPH_TIMEOUT is
#: (600 s for the whole operation, where it was 300 s a statement).
#: An operation past it answers ``timeout`` in words that name this limit.
MAX_VECTOR_TIMEOUT = 600.0

#: pgvector HNSW cannot index vectors wider than this; a wider collection has no index.
HNSW_MAX_DIMS = 2000

#: The widest vector pgvector's ``vector`` type holds.
MAX_DIMS = 16000

#: HNSW build parameters: the defaults and the bounds ``rocketride_vector``'s schema sets.
DEFAULT_HNSW_M = 16
DEFAULT_HNSW_EF_CONSTRUCTION = 64
HNSW_M_RANGE = (2, 100)
HNSW_EF_CONSTRUCTION_RANGE = (4, 1000)

#: The bounds pgvector accepts for ``hnsw.ef_search``.
EF_SEARCH_RANGE = (1, 1000)

#: The most chunks a SQLite collection may hold and still be searched (C25).
SQLITE_MAX_CHUNKS = 200_000

#: The metrics a collection is scored by, and the pgvector operator of each.
METRICS = {'cosine': '<=>', 'l2': '<->', 'ip': '<#>'}

#: Other spellings of a metric: ``rocketride_vector``'s ``similarity`` says ``inner_product``.
METRIC_ALIASES = {'inner_product': 'ip'}

#: The HNSW operator class of each metric: it must match the search operator or Postgres ignores the index.
OPCLASSES = {'cosine': 'vector_cosine_ops', 'l2': 'vector_l2_ops', 'ip': 'vector_ip_ops'}

#: The width of the chunkId window ``render`` reads (``rocketride_vector``'s ``renderChunkSize``).
RENDER_WINDOW = 32 * 1024 * 1024

#: The most characters (Unicode code points) one ``render`` page holds: at most 4 MB of UTF-8.
RENDER_PAGE_CHARS = 1_000_000

#: A ``render`` version as a request may carry it: the object's row count in ASCII digits (a 64-bit count, at most
#: 19 digits), a dot, and the digest of its rows' ids and content, 32 lowercase hex digits (:data:`PG_SQL`'s
#: ``render_page`` says how it is made). Matched whole (``fullmatch``), so its length is bounded; it is only ever
#: compared as a string, never parsed and never put into SQL.
RENDER_VERSION = re.compile(r'[0-9]{1,19}\.[0-9a-f]{32}')

#: The version of an object with no rows (an absent collection holds none).
EMPTY_RENDER_VERSION = '0.' + '0' * 32

#: The kind of the refusal of a ``render`` page whose object changed since the version the request carries.
KIND_DOCUMENT_CHANGED = 'document_changed'

#: The most chunks one ``upsert`` takes.
MAX_UPSERT_CHUNKS = MAX_ROWS

#: A hybrid search's rankings by name, each the parts ``hybrid_search`` puts in: ``k``, reciprocal rank fusion's
#: constant (each list adds weight / (k + rank) to a row's merged score; Cormack, Clarke and Buettcher, 2009), so a
#: row high on both lists passes a row first on only one; ``keyword_weight``, a keyword rank's weight, a meaning
#: rank's being 1; and ``rank_normalization``, ts_rank_cd's normalization argument for the keyword list.
#:
#: - ``standard`` (the default): k 60, equal weights, ts_rank_cd's own rank.
#: - ``catalog``, for short catalog entries (MCP search's function and pipe rows): k 5, since the two lists are short
#:   and their first few rows carry the signal; a keyword weight of 0.6, since one shared common word ("file",
#:   "report") places a row on the keyword list; and normalization 1, which divides a row's rank by 1 + the log of
#:   its length in words, so a long row does not outrank a short one on how often it uses the query's words.
HYBRID_RANKINGS: Dict[str, Dict[str, str]] = {
    'standard': {'k': '60', 'keyword_weight': '1', 'rank_normalization': ''},
    'catalog': {'k': '5', 'keyword_weight': '0.6', 'rank_normalization': ', 1'},
}

#: The ranking of a hybrid search that names none.
DEFAULT_HYBRID_RANKING = 'standard'

#: How deep each list of a hybrid search reads: this many times the rows asked for, so a row just under the limit
#: on both lists still reaches the merge.
HYBRID_DEPTH = 4

#: The generated column a collection made with ``keywords`` has (its content's words, under a GIN index).
KEYWORDS_COLUMN = 'keywords'

#: The operations' default page sizes (interface §1.5), used when neither the
#: argument nor the filter names one.
DEFAULT_SEARCH_LIMIT = 10
DEFAULT_GET_LIMIT = 100
DEFAULT_LIST_LIMIT = 100
DEFAULT_PATHS_LIMIT = 1000

#: The writable columns of a collection, in ``create_collection``'s order.
CHUNK_COLUMNS = (
    'content',
    'objectId',
    'nodeId',
    'parent',
    'permissionId',
    'isDeleted',
    'chunkId',
    'isTable',
    'tableId',
    'vectorSize',
    'modelName',
    'embedding',
)

#: A stored row's keys on the wire, by the column name the database reports
#: (Postgres folds unquoted names to lower case): ``_convertToDocs``'s key map,
#: plus ``content`` and ``embedding``. A column outside it is not returned.
ROW_KEYS = {name.lower(): name for name in ('id',) + CHUNK_COLUMNS}

#: Every column a collection's table has (``create_collection``): a table without one of them is not a collection,
#: and the vector door neither drops nor counts it.
COLLECTION_COLUMNS = ('id',) + CHUNK_COLUMNS

#: The SQLite table that records each collection's metric (the one fact Postgres keeps in its
#: index's operator class). Its quoted name holds a dot, so no collection can be called it.
SQLITE_META_TABLE = '"rocketride.vector"'

#: Rows one round trip of a Postgres server-side cursor fetches at most.
FETCH_BATCH = 500

#: A row read larger than this (its values' lengths) ends batching: from it on every fetch takes one
#: row. Below it a batch is as many rows as fit the room left under :data:`MAX_RESULT_BYTES` at this size each.
#: The bytes a Postgres read sends are bounded on the server (:class:`_Shape`, ``byte_guard``), so this rule
#: shapes round trips only: no batch can hold more than the server sends, at most :data:`MAX_RESULT_BYTES` of values.
FETCH_ROW_THRESHOLD = MAX_RESULT_BYTES // FETCH_BATCH

#: The longest string or BLOB a SQLite vector connection builds or binds (``SQLITE_LIMIT_LENGTH``):
#: no value larger than a reply can carry. Set where the driver can (Python 3.11 and later).
SQLITE_MAX_LENGTH = MAX_RESULT_BYTES

#: Seconds a collection's setup facts (vector size, model, setup rows, recorded metric) are served from
#: :data:`SETUPS` to a read; the entries the cache holds at most.
SETUP_TTL = 60.0
SETUP_CACHE_LIMIT = 1024

#: The server-side (named) cursor every Postgres row read goes through, so rows arrive as they are fetched
#: instead of all at once in libpq's buffer.
_ROWS_CURSOR = 'rr_vector_rows'

#: A stored row's columns, as the door projects them on Postgres: ``id`` and the writable ones, in
#: ``create_collection``'s order.
ROW_COLUMNS = ('id',) + CHUNK_COLUMNS

#: The score ``_convertToDocs`` gives a distance (:func:`score_of`), in SQL over a search's ``distance`` column:
#: float8 arithmetic, the same IEEE operations Python does on the same double, so a row is kept by the server
#: exactly when :func:`score_of` keeps it. Every operator is pg_catalog's (``_op``): the tenant
#: owns the session's search_path and may create ``public.-``; the unary minus is the prefix form of the same.
_PG_SCORE = {
    'cosine': f'1::pg_catalog.float8 {_op("-")} distance',
    'l2': f'1::pg_catalog.float8 {_op("/")} (1::pg_catalog.float8 {_op("+")} distance)',
    'ip': f'{_op("-")} distance',
}

#: SQLite virtual-machine steps between two looks at the operation's deadline.
SQLITE_PROGRESS_STEPS = 1000

#: The fixed sentences of a connect or login failure: never the driver's text, which names the
#: host, its address, the port, the role and the database.
PG_CONNECT_FAILED = 'could not connect to the vector database'
SQLITE_OPEN_FAILED = 'could not open the vector database'

#: The refusal of a keyword index where the store keeps its vectors in SQLite.
KEYWORDS_NEED_POSTGRES = (
    'a keyword index needs the PostgreSQL vector store (RocketRide cloud, or a self-hosted server with a database '
    'broker); this server keeps vectors in SQLite'
)


def _no_keywords(collection: str) -> str:
    """The refusal of a keyword index's use on a collection made without one: the table is never rebuilt."""
    return (
        f'the collection {collection} was made without a keyword index, and one is never added to an existing '
        'collection: hybrid search needs a new collection made with keywords'
    )


#: The largest whole number either database holds (a 64-bit signed integer); a larger argument is refused.
_MAX_INT = 2**63 - 1

#: The savepoint one operation runs in inside the handle's own transaction: a refusal or a cap of the door's
#: own undoes that operation alone, and the transaction goes on.
_OP_SAVEPOINT = 'rr_vector_op'

#: The words of the handle's own transaction (begin, commit, rollback), as the database door's kinds carry them.
TRANSACTION_ALREADY_OPEN = 'a vector transaction is already open on this handle: commit or roll it back first'
TRANSACTION_ABORTED_NOW = (
    'the vector transaction is aborted and nothing of it will be saved: roll it back, then begin again'
)
NO_TRANSACTION_OPEN = 'no vector transaction is open on this handle'
TRANSACTION_ABORTED = 'the vector transaction was aborted by an earlier failure: roll it back, then begin again'
ABORTED_COMMIT = (
    'the vector transaction was aborted by an earlier failure, so the commit rolled it back; nothing of it was saved'
)
LOST = 'the connection to the vector database was lost; the transaction ended without its commit'
NOT_COMMITTED = 'the vector database refused the commit; the transaction was rolled back and nothing of it was saved'

# ==== The statements =========================================================

#: The Postgres statements. Those named as in ``rocketride_vector.py``'s ``SQL_QUERIES`` and
#: ``pgvector_store.py``'s ``SEARCH_SQL`` are theirs, character for character, but
#: ``search_keyword``: it gains ``get_documents``'s stable order and an OFFSET, so a match
#: past the caps reads in pages (today's had no order, and no rank to order by); and
#: ``semantic_search_exact``: its filter and order name pg_catalog's operators and type.
#: The door's own catalog, lock and search-filter SQL names every operator, function, type and catalog relation in
#: pg_catalog (the tenant owns the session's search_path and may create objects in its schema).
#: pgvector's ``{similarity_operator}`` (``<=>``, ``<->``, ``<#>``) is left as it is: it lives in the vector
#: extension's schema, not pg_catalog, so no pg_catalog name exists for it.
#: The statements carried character for character from rocketride_vector, and render_page, are left unqualified:
#: they read and write only the tenant's own rows, so a tenant subverting them changes only its own answers, and
#: every read of them is still bounded in bytes by byte_guard.
PG_SQL = {
    'check_collection_exists': (
        'SELECT EXISTS (SELECT FROM pg_catalog.pg_tables '
        "WHERE (schemaname OPERATOR(pg_catalog.=) 'public') AND (tablename OPERATOR(pg_catalog.=) %s))"
    ),
    # fmt: off
    'create_collection': (
        'CREATE TABLE IF NOT EXISTS {collection} (id bigserial PRIMARY KEY, content text, objectId text, nodeId text, parent text, permissionId int, isDeleted boolean, chunkId int, isTable boolean, tableId int, vectorSize int, modelName text, embedding vector({vector_size}));'
    ),
    # fmt: on
    'count_documents': 'SELECT COUNT(*) FROM {collection}',
    'search_keyword': 'SELECT * FROM {collection} WHERE content LIKE %s {where_clause} ORDER BY objectId, chunkId, id LIMIT %s OFFSET %s',
    'get_documents': 'SELECT * FROM {collection} {where_clause} ORDER BY objectId, chunkId, id LIMIT %s OFFSET %s',
    'get_paths': 'SELECT DISTINCT ON (parent) parent, objectId FROM {collection} WHERE {where_clause} ORDER BY parent, objectId, id OFFSET %s LIMIT %s',
    'list_documents': 'SELECT objectId, MIN(parent), COUNT(*) FROM {collection} WHERE {where_clause} GROUP BY objectId ORDER BY objectId OFFSET %s LIMIT %s',
    'count_listed_documents': 'SELECT COUNT(DISTINCT objectId) FROM {collection} WHERE {where_clause}',
    'insert_chunk': 'INSERT INTO {collection} ({columns}) VALUES ({placeholders})',
    'delete_by_object_ids': 'DELETE FROM {collection} WHERE objectId = ANY(%s)',
    'mark_deleted': 'UPDATE {collection} SET isDeleted = TRUE WHERE objectId = ANY(%s)',
    'mark_active': 'UPDATE {collection} SET isDeleted = FALSE WHERE objectId = ANY(%s)',
    'render_document': 'SELECT content, chunkId FROM {collection} WHERE objectId = %s AND chunkId >= %s AND chunkId < %s ORDER BY chunkId',
    # The door's own render: render_document's rows, one per chunkId (its highest id), each with its
    # length, where its text ends in the whole and the whole's length; only the chunks a page [offset, end) covers,
    # with their content, and the last chunk (its content NULL unless covered), in chunkId order, so a page reads
    # what it needs. render_document stays as rocketride_vector wrote it, unused by the door.
    # Every row also carries the object's version, of this same snapshot (one statement, one snapshot): the
    # count of the rows the window holds (all of them, before one per chunkId is kept) and a digest bound to their
    # content and place. Each row is hashed as md5(id || ':' || chunkId || ':' || md5(content)), a NULL content as
    # ''; the row hashes are joined in id order and the join is hashed again: md5(string_agg(row hash, ',' ORDER BY
    # id)). The digest is of the exact list of (id, chunkId, content) triples, so it changes when any row is added,
    # removed or edited in place (an UPDATE through the database door changes no id), when two rows swap their
    # content, and when rows swap their chunkIds (the same rows and contents in another order). It is not a sum
    # or an XOR, in which two different sets of rows can cancel to one value (ids taken at INSERT and committed out
    # of order can give two sets of one highest id, count and sum), and nothing in it is integer arithmetic, so no
    # id overflows it. A collection dropped and made again with the same ids and different content gets another
    # digest; with the same ids and the same content it gets the same one, which is harmless: its text is the
    # same. md5 is a fingerprint here, not a secret: the rows are the tenant's own, so only the tenant could
    # contrive a collision, and only against its own reads. SQLite makes the same digest with rr_digest.
    # Each page reads every row's content of the window to hash it; nothing is stored or migrated for it.
    # The count and the digest are uncorrelated scalar subqueries, which PostgreSQL runs as InitPlans: once a
    # statement, whatever the plan, on every version. As a joined subquery, the planner recomputed them for every
    # page row whenever it took the page's rows for one (a nested loop with no Materialize): 251 full digests of the
    # object for one page.
    'render_page': (
        'SELECT w.chunkId AS chunk_id, w.len AS len, w.pos_end AS pos_end, w.total AS total, '
        'CASE WHEN w.pos_end > %s AND w.pos_end - w.len < %s '
        'THEN (SELECT r.content FROM {collection} AS r WHERE r.id = w.id) END AS content, '
        '(SELECT COUNT(*) FROM {collection} WHERE objectId = %s AND chunkId >= %s AND chunkId < %s) AS n_rows, '
        "(SELECT md5(string_agg(md5(id::text || ':' || COALESCE(chunkId::text, '') || ':' || "
        "md5(COALESCE(content, ''))), ',' ORDER BY id)) "
        'FROM {collection} WHERE objectId = %s AND chunkId >= %s AND chunkId < %s) AS digest '
        'FROM (SELECT id, chunkId, len, '
        'SUM(len) OVER (ORDER BY chunkId ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS pos_end, '
        'SUM(len) OVER () AS total '
        'FROM (SELECT id, chunkId, COALESCE(char_length(content), 0) AS len, '
        'ROW_NUMBER() OVER (PARTITION BY chunkId ORDER BY id DESC) AS rn '
        'FROM {collection} WHERE objectId = %s AND chunkId >= %s AND chunkId < %s) AS latest '
        'WHERE rn = 1) AS w '
        'WHERE (w.pos_end > %s AND w.pos_end - w.len < %s) OR w.pos_end = w.total ORDER BY w.chunkId'
    ),
    # render_page's version alone, no content read out: the count and the digest of the same window, as it makes
    # them. A request that carries a version whose page passes the byte cap is checked against it (_render).
    'render_version': (
        'SELECT (SELECT COUNT(*) FROM {collection} WHERE objectId = %s AND chunkId >= %s AND chunkId < %s) AS n_rows, '
        "(SELECT md5(string_agg(md5(id::text || ':' || COALESCE(chunkId::text, '') || ':' || "
        "md5(COALESCE(content, ''))), ',' ORDER BY id)) "
        'FROM {collection} WHERE objectId = %s AND chunkId >= %s AND chunkId < %s) AS digest'
    ),
    # fmt: off
    'create_hnsw_index': (
        'CREATE INDEX IF NOT EXISTS {index_name} ON {collection} USING hnsw (embedding {opclass}) WITH (m = {m}, ef_construction = {ef_construction});'
    ),
    # fmt: on
    'semantic_search': 'SELECT *, embedding {similarity_operator} %s AS distance FROM {collection} {where_clause} ORDER BY distance LIMIT %s',
    'semantic_search_exact': (
        'SELECT * FROM (SELECT *, embedding {similarity_operator} %s AS distance '
        'FROM {collection} {where_clause}) AS candidates '
        "WHERE (distance OPERATOR(pg_catalog.<) 'Infinity'::pg_catalog.float8) "
        'ORDER BY (distance OPERATOR(pg_catalog.+) 0) LIMIT %s'
    ),
    'pgvector_version': "SELECT extversion FROM pg_catalog.pg_extension WHERE extname OPERATOR(pg_catalog.=) 'vector'",
    'set_iterative_scan': 'SET LOCAL hnsw.iterative_scan = strict_order',
    # IN is = ANY under the = the search_path finds, so it is written as two qualified comparisons
    'ann_index_exists': (
        'SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_index i '
        'JOIN pg_catalog.pg_class c ON (c.oid OPERATOR(pg_catalog.=) i.indexrelid) '
        'JOIN pg_catalog.pg_am a ON (a.oid OPERATOR(pg_catalog.=) c.relam) '
        'WHERE (i.indrelid OPERATOR(pg_catalog.=) pg_catalog.to_regclass(%s)) AND i.indisvalid '
        "AND ((a.amname OPERATOR(pg_catalog.=) 'hnsw') OR (a.amname OPERATOR(pg_catalog.=) 'ivfflat')))"
    ),
    # The door's own: a bound on every statement, a search's ef_search, the
    # setup record and the metric (the HNSW index's operator class), the lock
    # that keeps two ensures of one collection apart, and drop.
    'set_statement_timeout': 'SET LOCAL statement_timeout = %s',
    'set_ef_search': 'SET LOCAL hnsw.ef_search = %s',
    'control_row': 'SELECT vectorSize, modelName FROM {collection} WHERE objectId = %s LIMIT 2',
    # A read's view of the setup record: the first one and how many there are, whatever that is
    'setup_record': (
        'SELECT vectorSize, modelName, COUNT(*) OVER () FROM {collection} WHERE objectId = %s ORDER BY id LIMIT 1'
    ),
    'collection_metric': (
        'SELECT opc.opcname FROM pg_catalog.pg_index i '
        'JOIN pg_catalog.pg_class c ON (c.oid OPERATOR(pg_catalog.=) i.indexrelid) '
        'JOIN pg_catalog.pg_am a ON (a.oid OPERATOR(pg_catalog.=) c.relam) '
        'JOIN pg_catalog.pg_opclass opc ON (opc.oid OPERATOR(pg_catalog.=) i.indclass[0]) '
        'WHERE (i.indrelid OPERATOR(pg_catalog.=) pg_catalog.to_regclass(%s)) '
        "AND (a.amname OPERATOR(pg_catalog.=) 'hnsw') ORDER BY c.relname LIMIT 1"
    ),
    'lock_collection': 'SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext(%s))',
    'drop_collection': 'DROP TABLE IF EXISTS {collection}',
    # The table's column names, resolved as the statements resolve the name
    'collection_columns': (
        'SELECT attname FROM pg_catalog.pg_attribute '
        'WHERE (attrelid OPERATOR(pg_catalog.=) pg_catalog.to_regclass(%s)) '
        'AND (attnum OPERATOR(pg_catalog.>) 0) AND NOT attisdropped'
    ),
    # A collection made with keywords: its content's words, kept by Postgres as the content changes, and their GIN
    # index (named by Postgres, so no table's name can take it). English stemming and stop words.
    'add_keywords': (
        'ALTER TABLE {collection} ADD COLUMN keywords pg_catalog.tsvector GENERATED ALWAYS AS '
        "(pg_catalog.to_tsvector('pg_catalog.english'::pg_catalog.regconfig, COALESCE(content, ''))) STORED"
    ),
    'create_keywords_index': 'CREATE INDEX ON {collection} USING gin (keywords)',
    # Ranked hybrid search. The keyword list: rows holding any of the text's words (plainto_tsquery's own output
    # with its ANDs made ORs), best ts_rank_cd first. The meaning list: the nearest rows, as a bounded search reads
    # them, that {keep} keeps. Each list's first %s rows, ranked 1, 2, ...; a row's merged score adds
    # {keyword_weight} / ({k} + rank) for the keyword list and 1 / ({k} + rank) for the meaning list; the first %s
    # rows by merged score, each whole, with the distance of each meaning hit (the caller's relevance floor reads its
    # score). {k}, {keyword_weight} and {rank_normalization} are the ranking's (HYBRID_RANKINGS).
    'hybrid_search': (
        "WITH q AS (SELECT pg_catalog.replace(pg_catalog.plainto_tsquery('pg_catalog.english'::pg_catalog.regconfig, "
        "%s)::pg_catalog.text, ' & ', ' | ')::pg_catalog.tsquery AS query), "
        'keyword AS (SELECT id, pg_catalog.row_number() OVER '
        '(ORDER BY pg_catalog.ts_rank_cd(keywords, q.query{rank_normalization}) DESC, id) AS rank '
        'FROM {collection}, q WHERE (keywords OPERATOR(pg_catalog.@@) q.query) {and_filter} ORDER BY rank LIMIT %s), '
        'meaning AS (SELECT id, distance, pg_catalog.row_number() OVER (ORDER BY distance, id) AS rank '
        'FROM (SELECT id, embedding {similarity_operator} %s AS distance FROM {collection} {where_clause} '
        'ORDER BY distance LIMIT %s) AS nearest WHERE {keep}), '
        'fused AS (SELECT COALESCE(keyword.id, meaning.id) AS hit, keyword.rank AS keyword_rank, '
        'meaning.rank AS meaning_rank, meaning.distance AS meaning_distance, '
        'COALESCE({keyword_weight}::pg_catalog.float8 OPERATOR(pg_catalog./) '
        '({k}::pg_catalog.float8 OPERATOR(pg_catalog.+) keyword.rank), 0) OPERATOR(pg_catalog.+) '
        'COALESCE(1::pg_catalog.float8 OPERATOR(pg_catalog./) '
        '({k}::pg_catalog.float8 OPERATOR(pg_catalog.+) meaning.rank), 0) AS fused '
        'FROM keyword FULL JOIN meaning ON (keyword.id OPERATOR(pg_catalog.=) meaning.id)) '
        'SELECT found.*, fused.fused, fused.keyword_rank, fused.meaning_rank, fused.meaning_distance '
        'FROM fused JOIN {collection} AS found ON (found.id OPERATOR(pg_catalog.=) fused.hit) '
        'ORDER BY fused.fused DESC, found.id LIMIT %s'
    ),
}

#: The SQLite statements: the Postgres ones in SQLite's words. ``= ANY(%s)`` becomes a
#: ``json_each`` of one bound JSON array (no bound-variable limit), ``DISTINCT ON`` a
#: window, ``OFFSET x LIMIT y`` ``LIMIT y OFFSET x``, and ``vector(n)`` a BLOB.
SQLITE_SQL = {
    'check_collection_exists': "SELECT EXISTS (SELECT 1 FROM sqlite_master WHERE type = 'table' AND lower(name) = ?)",
    # fmt: off
    'create_collection': (
        'CREATE TABLE IF NOT EXISTS {collection} (id INTEGER PRIMARY KEY AUTOINCREMENT, content TEXT, objectId TEXT, nodeId TEXT, parent TEXT, permissionId INTEGER, isDeleted BOOLEAN, chunkId INTEGER, isTable BOOLEAN, tableId INTEGER, vectorSize INTEGER, modelName TEXT, embedding BLOB)'
    ),
    # fmt: on
    'count_documents': 'SELECT COUNT(*) FROM {collection}',
    'search_keyword': 'SELECT * FROM {collection} WHERE content LIKE ? {where_clause} ORDER BY objectId, chunkId, id LIMIT ? OFFSET ?',
    'get_documents': 'SELECT * FROM {collection} {where_clause} ORDER BY objectId, chunkId, id LIMIT ? OFFSET ?',
    'get_paths': (
        'SELECT parent, objectId FROM (SELECT parent, objectId, '
        'ROW_NUMBER() OVER (PARTITION BY parent ORDER BY objectId, id) AS rn '
        'FROM {collection} WHERE {where_clause}) WHERE rn = 1 '
        'ORDER BY parent IS NULL, parent LIMIT ? OFFSET ?'
    ),
    'list_documents': 'SELECT objectId, MIN(parent), COUNT(*) FROM {collection} WHERE {where_clause} GROUP BY objectId ORDER BY objectId LIMIT ? OFFSET ?',
    'count_listed_documents': 'SELECT COUNT(DISTINCT objectId) FROM {collection} WHERE {where_clause}',
    'insert_chunk': 'INSERT INTO {collection} ({columns}) VALUES ({placeholders})',
    'delete_by_object_ids': 'DELETE FROM {collection} WHERE objectId IN (SELECT value FROM json_each(?))',
    'mark_deleted': 'UPDATE {collection} SET isDeleted = 1 WHERE objectId IN (SELECT value FROM json_each(?))',
    'mark_active': 'UPDATE {collection} SET isDeleted = 0 WHERE objectId IN (SELECT value FROM json_each(?))',
    'render_document': 'SELECT content, chunkId FROM {collection} WHERE objectId = ? AND chunkId >= ? AND chunkId < ? ORDER BY chunkId',
    # Postgres's render_page, with its version; a length in characters counted past a NUL too (rr_length, the door's
    # own function: SQLite's length() stops at a NUL, and replace() will not replace one), and the digest made by
    # rr_digest, the door's own aggregate (:class:`_RowsDigest`): the same digest Postgres makes of the same rows
    'render_page': (
        'SELECT w.chunkId AS chunk_id, w.len AS len, w.pos_end AS pos_end, w.total AS total, '
        'CASE WHEN w.pos_end > ? AND w.pos_end - w.len < ? '
        'THEN (SELECT r.content FROM {collection} AS r WHERE r.id = w.id) END AS content, '
        '(SELECT COUNT(*) FROM {collection} WHERE objectId = ? AND chunkId >= ? AND chunkId < ?) AS n_rows, '
        '(SELECT rr_digest(id, chunkId, content) FROM {collection} WHERE objectId = ? AND chunkId >= ? AND chunkId < ?) '
        'AS digest '
        'FROM (SELECT id, chunkId, len, '
        'SUM(len) OVER (ORDER BY chunkId ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS pos_end, '
        'SUM(len) OVER () AS total '
        'FROM (SELECT id, chunkId, COALESCE(rr_length(content), 0) AS len, '
        'ROW_NUMBER() OVER (PARTITION BY chunkId ORDER BY id DESC) AS rn '
        'FROM {collection} WHERE objectId = ? AND chunkId >= ? AND chunkId < ?) AS latest '
        'WHERE rn = 1) AS w '
        'WHERE (w.pos_end > ? AND w.pos_end - w.len < ?) OR w.pos_end = w.total ORDER BY w.chunkId'
    ),
    # Postgres's render_version: render_page's count and digest alone
    'render_version': (
        'SELECT (SELECT COUNT(*) FROM {collection} WHERE objectId = ? AND chunkId >= ? AND chunkId < ?) AS n_rows, '
        '(SELECT rr_digest(id, chunkId, content) FROM {collection} WHERE objectId = ? AND chunkId >= ? AND chunkId < ?) '
        'AS digest'
    ),
    # Only a blob of the collection's width is read whole (length() reads no blob): a batch is bounded in bytes
    'search_embeddings': (
        'SELECT id, CASE WHEN length(embedding) = ? THEN embedding END FROM {collection} {where_clause} ORDER BY id'
    ),
    'rows_by_id': 'SELECT * FROM {collection} WHERE id IN (SELECT value FROM json_each(?))',
    'control_row': 'SELECT vectorSize, modelName FROM {collection} WHERE objectId = ? LIMIT 2',
    'setup_record': (
        'SELECT vectorSize, modelName, COUNT(*) OVER () FROM {collection} WHERE objectId = ? ORDER BY id LIMIT 1'
    ),
    'create_meta': f'CREATE TABLE IF NOT EXISTS {SQLITE_META_TABLE} (collection TEXT PRIMARY KEY, metric TEXT NOT NULL)',
    'meta_exists': "SELECT EXISTS (SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'rocketride.vector')",
    'set_metric': f'INSERT OR REPLACE INTO {SQLITE_META_TABLE} (collection, metric) VALUES (?, ?)',
    'collection_metric': f'SELECT metric FROM {SQLITE_META_TABLE} WHERE collection = ?',
    'forget_metric': f'DELETE FROM {SQLITE_META_TABLE} WHERE collection = ?',
    'drop_collection': 'DROP TABLE IF EXISTS {collection}',
    'collection_columns': 'SELECT name FROM pragma_table_info(?)',
}

#: SQLite connection pragmas: the OSS database plan's three, plus a case-sensitive
#: LIKE so ``keyword`` matches as Postgres's LIKE does.
SQLITE_PRAGMAS = (
    'PRAGMA journal_mode = WAL',
    'PRAGMA busy_timeout = 5000',
    'PRAGMA foreign_keys = ON',
    'PRAGMA case_sensitive_like = ON',
)

#: Rows the SQLite ranking reads at a time.
_SQLITE_BATCH = 4096


# ==== Embeddings on the wire =================================================


def encode_embedding(vector: Any) -> str:
    """
    Write an embedding as the wire carries it.

    Args:
        vector: A sequence of numbers or a numpy array.

    Returns:
        Base64 of the vector as little-endian float32.
    """
    return base64.b64encode(np.asarray(vector, dtype='<f4').tobytes()).decode('ascii')


def decode_embedding(value: Any, name: str = 'embedding') -> np.ndarray:
    """
    Read an embedding the wire carries.

    Args:
        value: Base64 of a little-endian float32 vector.
        name: The argument's name, for the error.

    Returns:
        The vector, as float32.

    Raises:
        ValueError: Not base64, not a whole number of float32 values, empty, or not finite.
    """
    if not isinstance(value, str):
        raise ValueError(f'{name} must be base64 of little-endian float32')
    try:
        raw = base64.b64decode(value.encode('ascii'), validate=True)
    except (ValueError, UnicodeEncodeError):
        raise ValueError(f'{name} is not valid base64') from None
    if not raw or len(raw) % 4:
        raise ValueError(f'{name} must hold at least one float32 value, 4 bytes each')
    vector = np.frombuffer(raw, dtype='<f4')
    if not np.all(np.isfinite(vector)):
        raise ValueError(f'{name} holds a value that is not a finite number')
    return vector


def _embedding_out(value: Any) -> Optional[str]:
    """
    A stored embedding as the wire carries it.

    Postgres returns pgvector's text form (``[1,2,3]``; this process registers
    no pgvector type), SQLite the float32 blob.
    """
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        return base64.b64encode(raw).decode('ascii') if len(raw) % 4 == 0 else None
    if isinstance(value, str):
        body = value.strip().strip('[]').strip()
        return encode_embedding(np.array(body.split(','), dtype=np.float32) if body else [])
    return encode_embedding(value)


# ==== Arguments ==============================================================


_MISSING = object()

#: PostgreSQL's identifier length (NAMEDATALEN - 1): a longer name is cut to it.
PG_MAX_IDENTIFIER = 63

#: The suffix of a collection's HNSW index name, as ``rocketride_vector`` named it.
_HNSW_SUFFIX = '_embedding_hnsw'


def pg_relation(collection: str) -> str:
    """
    A validated collection's table as the PostgreSQL statements name it: ``public."<name folded to lower case>"``.

    Quoted, so a name that is a reserved word (``user``, ``order``) is still a
    table's; in ``public``, the schema the existence check reads, so no name
    resolves through the search_path to another schema's relation
    (``pg_class``); folded to lower case first, as PostgreSQL folds the
    unquoted name ``rocketride_vector`` wrote, so every table made before is
    the one named. The name holds no quote (:data:`VALID_COLLECTION`).
    """
    return 'public."' + collection.lower() + '"'


def hnsw_index_name(collection: str) -> str:
    """
    The name of a collection's HNSW index: ``<collection>_embedding_hnsw`` when that fits PostgreSQL's 63 bytes.

    A longer one was cut by PostgreSQL, and for a 63-character collection the
    cut name IS the table's, so ``CREATE INDEX IF NOT EXISTS`` skipped it: no
    index, sequential searches, and ``info`` reporting no metric. A name
    that does not fit is the collection's first 38 characters, 10 hex
    characters of a hash of its folded name, and ``_hnsw``
    (54 characters), so two long collections that share a start still get two
    indexes. Only a new collection's index is named here (``create``), and
    the metric is read from whatever HNSW index the table has, so a long
    collection made before keeps its index as it is.

    Args:
        collection: The validated collection name (ASCII).

    Returns:
        The index name, at most 63 characters.
    """
    name = f'{collection}{_HNSW_SUFFIX}'
    if len(name) <= PG_MAX_IDENTIFIER:
        return name
    digest = hashlib.sha256(collection.lower().encode('ascii')).hexdigest()[:10]
    return f'{collection[:38]}_{digest}_hnsw'


def _collection(args: Dict[str, Any]) -> str:
    """Return the validated ``collection`` argument (never interpolated otherwise)."""
    name = args.get('collection')
    if not isinstance(name, str) or not VALID_COLLECTION.fullmatch(name):
        raise ValueError(
            f'Invalid collection name: {name!r}. Must be a valid PostgreSQL identifier '
            '(letters, digits, underscores; max 63 chars).'
        )
    return name


def _refuse_pragma_name(collection: str) -> None:
    """
    Refuse a new collection whose name the doors' SQLite guard will not read.

    ``sqlite_guard`` denies reading ``pragma_<name>`` when ``<name>`` is a
    pragma it does not allow (``pragma_stats``, ``pragma_threads``): such a
    collection would be created and then unreadable. The guard's own
    authorizer decides, for a read of a table of that name, so the rule is
    the guard's and never a copy of its list: ``pragma_docs`` (no pragma) and
    ``pragma_table_info`` (an allowed one) pass. Refused on both dialects: a
    collection moves between OSS (SQLite) and SaaS (Postgres) unchanged.

    Raises:
        DoorRefusal: The name is such a pragma function's.
    """
    if sqlite_guard.authorizer(sqlite3.SQLITE_READ, collection, 'id', 'main', None) == sqlite3.SQLITE_DENY:
        raise DoorRefusal(
            f'the collection name {collection!r} is the name of an SQLite pragma function, which the doors never '
            'read on SQLite; a collection must be readable on SQLite and on Postgres alike, so choose another name'
        )


def _int(args: Dict[str, Any], key: str, default: Any, lo: int, hi: Optional[int] = None) -> Any:
    """Return an integer argument within ``[lo, hi]``; ``default`` when absent or None."""
    value = args.get(key, None)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f'{key} must be an integer')
    if abs(value) > _MAX_INT:
        # 10**400 is valid JSON; bound to SQLite it raised OverflowError, a transport failure
        raise ValueError(f'{key} is larger than a 64-bit integer')
    if value < lo or (hi is not None and value > hi):
        raise ValueError(f'{key} must be between {lo} and {hi}' if hi is not None else f'{key} must be at least {lo}')
    return value


def _bool(args: Dict[str, Any], key: str, default: bool) -> bool:
    """Return a boolean argument; ``default`` when absent or None."""
    value = args.get(key, None)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ValueError(f'{key} must be true or false')
    return value


def _optional_str(args: Dict[str, Any], key: str) -> Optional[str]:
    """Return a string argument, or None when absent or None."""
    value = args.get(key, None)
    if value is not None and not isinstance(value, str):
        raise ValueError(f'{key} must be a string')
    return value


def _number(args: Dict[str, Any], key: str) -> Optional[float]:
    """Return a finite number argument, or None when absent or None."""
    value = args.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f'{key} must be a number')
    try:
        number = float(value)
    except OverflowError:
        # 10**400 is valid JSON; math.isfinite of it raised OverflowError, a transport failure
        raise ValueError(f'{key} must be a number a float can hold') from None
    if not math.isfinite(number):
        raise ValueError(f'{key} must be a number')
    return number


def _render_version(args: Dict[str, Any]) -> Optional[str]:
    """
    Return ``render``'s ``version`` argument, or None when absent or None.

    It is only ever compared, as a string, with the version the page's own
    statement computed: never read as a number, never put into SQL. So it
    must be exactly what a page answers (:data:`RENDER_VERSION`, matched
    whole), and anything else is refused as an argument of the wrong shape.
    """
    value = args.get('version', None)
    if value is None:
        return None
    if not isinstance(value, str) or not RENDER_VERSION.fullmatch(value):
        raise ValueError(
            'version must be the version a render page answered: a row count and 32 hex digits joined by a dot'
        )
    return value


class DocumentChanged(DoorRefusal):
    """
    A ``render`` page refused because its object changed since the version the request carries.

    Answered as ``{class: 'refused', kind: 'document_changed', message}``,
    with no text: the node reads the object again from its first page.
    """

    kind = KIND_DOCUMENT_CHANGED


def _refuse_setup_record_id(object_id: str, where: str) -> None:
    """
    Refuse a document id that is the setup record's.

    The setup record holds the collection's dims and model, and only
    ``ensure`` writes it. A document of its id could replace, remove or hide
    it, and every later write would be checked against what that document said.

    Raises:
        ValueError: The id is the setup record's.
    """
    if object_id == CONTROL_OBJECT_ID:
        raise ValueError(f"{where} {CONTROL_OBJECT_ID!r} is reserved for the collection's setup record")


def _object_ids(args: Dict[str, Any], key: str = 'objectIds') -> List[str]:
    """Return a list-of-strings argument of document ids: never the setup record's (:func:`_refuse_setup_record_id`)."""
    value = args.get(key)
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f'{key} must be a list of strings')
    for index, object_id in enumerate(value):
        _refuse_setup_record_id(object_id, f'{key}[{index}]')
    return value


def _raw_filter(args: Dict[str, Any]) -> Dict[str, Any]:
    """The ``filter`` argument as sent (``DocFilter.model_dump(mode='json')``), ``{}`` when absent."""
    value = args.get('filter')
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError('filter must be a DocFilter object')
    return value


def _filter(args: Dict[str, Any]) -> DocFilter:
    """Return the ``filter`` argument as a ``DocFilter``; an empty filter when absent."""
    try:
        return DocFilter.model_validate(_raw_filter(args))
    except ValidationError as exc:
        # The field names only: the error's own text repeats the values.
        names = ', '.join('.'.join(str(part) for part in err.get('loc', ())) for err in exc.errors())
        raise ValueError(f'filter is not a DocFilter (check {names or "its fields"})') from None


def _limit(args: Dict[str, Any], default: int, *, unbounded: bool) -> Optional[int]:
    """
    Return the page size: the ``limit`` argument, else the filter's ``limit``, else ``default``.

    None (from either) means no limit where ``unbounded`` (the result then
    overflows past :data:`MAX_ROWS`), as a ``DocFilter`` with ``limit=None``
    meant to ``rocketride_vector``; elsewhere it gives ``default``. A limit over
    :data:`MAX_ROWS` fails as an overflow, as the database door's ``maxRows`` does.
    """
    value = args.get('limit', _MISSING)
    if value is _MISSING:
        value = _raw_filter(args).get('limit', default)
    if value is None:
        return None if unbounded else default
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError('limit must be a whole number')
    if value > MAX_ROWS:
        raise DoorQueryFailure(KIND_OVERFLOW, f'limit {value} is over the vector door cap of {MAX_ROWS} rows')
    return value


def _offset(args: Dict[str, Any]) -> int:
    """Return the rows to skip: the ``offset`` argument, else the filter's ``offset``, else 0."""
    if args.get('offset') is not None:
        return _int(args, 'offset', 0, 0)
    return _int(_raw_filter(args), 'offset', 0, 0)


class _RowOut:
    """
    How a read's rows go on the wire: ``_row_out``, with the embedding only when ``withEmbeddings`` is true.

    A :data:`Convert`, and the columns a Postgres read projects for it
    (:attr:`columns`): the embedding is neither sent nor counted against the
    cap unless the call asked for it.
    """

    def __init__(self, with_embeddings: bool) -> None:
        """Keep whether the call asked for the embedding."""
        self.with_embeddings = with_embeddings
        self.columns: Tuple[str, ...] = tuple(
            column for column in ROW_COLUMNS if with_embeddings or column != 'embedding'
        )

    def __call__(self, record: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """One stored row as the wire carries it."""
        return _row_out(record, self.with_embeddings)


def _out(args: Dict[str, Any]) -> _RowOut:
    """
    How a read's rows go on the wire (:class:`_RowOut`).

    ``withEmbeddings`` (default false) is read by ``search``,
    ``keyword`` and ``get``, the operations that return chunks.
    """
    return _RowOut(_bool(args, 'withEmbeddings', False))


def _metric(value: Any, key: str = 'metric') -> str:
    """Return a metric's canonical name (``cosine``, ``l2`` or ``ip``; ``inner_product`` is ``ip``)."""
    if not isinstance(value, str):
        raise ValueError(f'{key} must be cosine, l2 or inner_product')
    metric = METRIC_ALIASES.get(value.lower(), value.lower())
    if metric not in METRICS:
        raise ValueError(f'{key} must be cosine, l2 or inner_product')
    return metric


def _chunk_row(chunk: Any, index: int, dims: int, model: str) -> Dict[str, Any]:
    """
    Turn one wire chunk into a row of :data:`CHUNK_COLUMNS`, for a collection of ``dims`` and ``model``.

    The fields a chunk leaves out are written as ``DocMetadata`` left them,
    NULL, except ``isDeleted`` (False: a chunk written is live), ``vectorSize``
    (the embedding's length) and ``modelName`` (``''``), as ``addChunks`` wrote them.
    A ``vectorSize`` given must be the collection's dims, and a ``modelName``
    given must be the collection's model when it has one (``''`` gives none). The objectId is
    never the setup record's: only ``ensure`` writes that.
    An ``isDeleted`` sent as null is stored NULL, as the driver stored it
    before the door: only a missing key is False. No read's
    ``isDeleted = false`` matches NULL, so such a chunk is never read as
    active, on either dialect.
    """
    where = f'chunks[{index}]'
    if not isinstance(chunk, dict):
        raise ValueError(f'{where} must be an object')

    def field(key: str, kind: type, required: bool = False) -> Any:
        value = chunk.get(key)
        if value is None:
            if required:
                raise ValueError(f'{where}.{key} is required')
            return None
        if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
            raise ValueError(f'{where}.{key} has the wrong type')
        if kind is int and abs(value) > _MAX_INT:
            raise ValueError(f'{where}.{key} is larger than a 64-bit integer')
        return value

    object_id = field('objectId', str, required=True)
    _refuse_setup_record_id(object_id, f'{where}.objectId')
    chunk_id = field('chunkId', int, required=True)
    embedding = decode_embedding(chunk.get('embedding'), f'{where}.embedding')
    if len(embedding) != dims:
        raise DoorRefusal(
            f'The collection uses a vector size of {dims} but the document has {len(embedding)} vector size'
        )
    is_deleted = field('isDeleted', bool)
    vector_size = field('vectorSize', int)
    if vector_size is not None and vector_size != dims:
        raise DoorRefusal(f"{where}.vectorSize is {vector_size}, but the collection's vectors have {dims} dimensions")
    model_name = field('modelName', str)
    # '' names no model (what a chunk read back carries when it was written without one), as a missing one does
    if model_name and model and model_name != model:
        raise DoorRefusal(f'{where}.modelName is {model_name!r}, but the collection was embedded with {model!r}')
    return {
        'content': field('content', str),
        'objectId': object_id,
        'nodeId': field('nodeId', str),
        'parent': field('parent', str),
        'permissionId': field('permissionId', int),
        'isDeleted': False if 'isDeleted' not in chunk else is_deleted,
        'chunkId': chunk_id,
        'isTable': field('isTable', bool),
        'tableId': field('tableId', int),
        'vectorSize': len(embedding) if vector_size is None else vector_size,
        'modelName': '' if model_name is None else model_name,
        'embedding': embedding,
    }


def _object_ids_to_replace(rows: Sequence[Dict[str, Any]]) -> List[str]:
    """The objects a write starts over: each whose chunk 0 is in the batch, once, in order (``objectIdsToReplace``)."""
    seen: List[str] = []
    for row in rows:
        if row['chunkId'] == 0 and row['objectId'] not in seen:
            seen.append(row['objectId'])
    return seen


def _control_row(dims: int, model: str) -> Dict[str, Any]:
    """The setup record ``createCollection`` writes: objectId ``schema``, deleted, a zero vector."""
    return {
        'content': '',
        'objectId': CONTROL_OBJECT_ID,
        'nodeId': None,
        'parent': None,
        'permissionId': None,
        'isDeleted': True,
        'chunkId': 0,
        'isTable': None,
        'tableId': None,
        'vectorSize': dims,
        'modelName': model,
        'embedding': np.zeros(dims, dtype='<f4'),
    }


# ==== Results ================================================================


def _row_out(record: Dict[str, Any], with_embeddings: bool) -> Dict[str, Any]:
    """
    One stored row as the wire carries it: every column of :data:`ROW_KEYS`, as stored.

    The keys are ``_convertToDocs``'s (``objectId``, ``chunkId`` ...), the
    embedding is base64 float32, and SQLite's 0/1 booleans are booleans.
    Nothing is defaulted: a NULL column is ``None``. The embedding is left
    out unless the call asked for it (``withEmbeddings``): the
    node throws it away, and the 64 MiB cap then counts what is sent.
    """
    out: Dict[str, Any] = {}
    for name, value in record.items():
        key = ROW_KEYS.get(name.lower())
        if key is None:
            continue
        if key == 'embedding':
            if not with_embeddings:
                continue
            value = _embedding_out(value)
        elif key in ('isDeleted', 'isTable') and value is not None:
            value = bool(value)
        out[key] = value
    return out


def score_of(distance: float, metric: str) -> float:
    """A distance as the score ``_convertToDocs`` gives it: cosine ``1 - d``, l2 ``1 / (1 + d)``, ip ``-d``."""
    if metric == 'l2':
        return 1.0 / (1.0 + distance)
    if metric == 'ip':
        return -distance
    return 1.0 - distance


def distances(matrix: np.ndarray, query: np.ndarray, metric: str) -> np.ndarray:
    """
    Score rows the way pgvector's operators do.

    Args:
        matrix: One embedding per row (n x dims).
        query: The query embedding (dims).
        metric: ``cosine`` (``<=>``: 1 - cosine similarity, NaN for a zero
            vector), ``l2`` (``<->``: Euclidean distance) or ``ip`` (``<#>``:
            the negative inner product).

    Returns:
        One distance per row, float64.
    """
    rows = matrix.astype(np.float64, copy=False)
    q = query.astype(np.float64, copy=False)
    if metric == 'l2':
        return np.sqrt(np.sum((rows - q) ** 2, axis=1))
    dots = rows @ q
    if metric == 'ip':
        return -dots
    with np.errstate(divide='ignore', invalid='ignore'):
        return 1.0 - dots / (np.linalg.norm(rows, axis=1) * np.linalg.norm(q))


#: A vector reply of at least this many JSON bytes reserves the rest of its charge before it is answered:
#: one listener page; a smaller one is charged what its read kept.
_TOP_UP_BYTES = 1024 * 1024


def _dumped(value: Any) -> int:
    """The length of ``json.dumps(value, default=str, separators=(',', ':'))``: ASCII, so its bytes too."""
    return len(json.dumps(value, default=str, separators=(',', ':')))


def _json_bytes(value: Any, depth: int = 2) -> int:
    """
    The bytes of ``value``'s compact JSON (as :func:`_bounded` measures it), counted a member at a time.

    A reply's whole JSON is never written to be measured: an object's or a
    list's members are measured one by one, ``depth`` levels down (a
    reply's ``items`` list, its ``paths`` map), each the length of its own
    ``json.dumps``; the separators, braces and keys are counted beside.

    Args:
        value: The value.
        depth: How many levels of containers are walked before a member is measured whole.

    Returns:
        Bytes.
    """
    if depth <= 0 or not isinstance(value, (dict, list, tuple)) or not value:
        return _dumped(value)
    if isinstance(value, dict):
        # Each member as json.dumps writes it in its object: '"key":value', its key as json.dumps converts it
        members = sum(_dumped({key: 0}) - 3 + _json_bytes(item, depth - 1) for key, item in value.items())
        return 2 + (len(value) - 1) + members
    return 2 + (len(value) - 1) + sum(_json_bytes(item, depth - 1) for item in value)


def _bounded(body: Dict[str, Any]) -> Dict[str, Any]:
    """Return ``body`` when it is within :data:`MAX_RESULT_BYTES`; an overflow otherwise."""
    _bounded_size(body)
    return body


def _bounded_size(body: Dict[str, Any]) -> int:
    """
    ``body``'s compact JSON bytes when within :data:`MAX_RESULT_BYTES`; an overflow otherwise.

    Counted a member at a time (:func:`_json_bytes`): the reply's JSON is
    never written whole to be measured, which held it twice, as a str and as
    its bytes.
    """
    size = _json_bytes(body)
    if size > MAX_RESULT_BYTES:
        raise DoorQueryFailure(KIND_OVERFLOW, f'the result is over the vector door cap of {MAX_RESULT_BYTES} bytes')
    return size


def _capped(rows: List[Any]) -> List[Any]:
    """Return ``rows`` when there are at most :data:`MAX_ROWS`; an overflow otherwise."""
    if len(rows) > MAX_ROWS:
        raise DoorQueryFailure(KIND_OVERFLOW, f'the result is over the vector door cap of {MAX_ROWS} rows')
    return rows


def _char_length(value: Any) -> Optional[int]:
    """SQLite's ``rr_length``: a text's characters (Unicode code points, a NUL counted), a blob's bytes, NULL's NULL."""
    if value is None:
        return None
    if isinstance(value, (str, bytes)):
        return len(value)
    return len(str(value))


def _md5(data: bytes) -> Any:
    """An md5 of ``data``, a fingerprint (``usedforsecurity=False``: it guards no secret)."""
    return hashlib.md5(data, usedforsecurity=False)


def _place_text(chunk_id: Any) -> str:
    """
    A row's chunkId as the row hash writes it: an integer in decimal, as Postgres's ``chunkId::text`` gives it.

    SQLite keeps whatever a write stored in its INTEGER column, a fraction too (0.25), so a value that is not a
    whole number is written in full (``repr``), never cut to an integer: two rows that swap 0.25 and 0.75 would
    otherwise hash alike. NULL is ``''``.
    """
    if chunk_id is None:
        return ''
    if isinstance(chunk_id, float):
        return str(int(chunk_id)) if chunk_id.is_integer() else repr(chunk_id)
    if isinstance(chunk_id, int):
        return str(chunk_id)
    return str(chunk_id)


def _row_digest(row_id: int, chunk_id: Any, content: Any) -> bytes:
    """
    One row's hash in ``render_page``'s version: md5 of ``"<id>:<chunkId>:<md5 hex of content>"``, as Postgres makes it.

    A NULL content is ``''``; a text is hashed as its UTF-8 bytes (Postgres's
    ``md5(text)``), a blob as its bytes, anything else as its text.
    """
    if content is None:
        data = b''
    elif isinstance(content, str):
        data = content.encode('utf-8', 'surrogatepass')
    elif isinstance(content, bytes):
        data = content
    else:
        data = str(content).encode('utf-8')
    place = _place_text(chunk_id)
    return _md5(f'{row_id}:{place}:{_md5(data).hexdigest()}'.encode('ascii')).digest()


class _RowsDigest:
    """
    SQLite's ``rr_digest(id, chunkId, content)``: ``render_page``'s digest, the one Postgres's statement makes.

    md5 of the rows' hashes (:func:`_row_digest`, in hex) joined by ``,`` in
    id order, NULL when there are none: Postgres's ``md5(string_agg(md5(id ||
    ':' || chunkId || ':' || md5(content)), ',' ORDER BY id))``. SQLite feeds an aggregate its
    rows in no promised order, so each row's 16-byte hash is kept with its id
    and they are put in id order at the end: one id and 16 bytes a row of the
    object, never its content.
    """

    def __init__(self) -> None:
        """No rows yet."""
        self._rows: List[Tuple[int, bytes]] = []

    def step(self, row_id: Any, chunk_id: Any, content: Any) -> None:
        """Take one row: its id and its hash."""
        self._rows.append((int(row_id), _row_digest(int(row_id), chunk_id, content)))

    def finalize(self) -> Optional[str]:
        """The digest, 32 lowercase hex digits; None for no rows."""
        if not self._rows:
            return None
        self._rows.sort(key=lambda row: row[0])
        return _md5(','.join(digest.hex() for _, digest in self._rows).encode('ascii')).hexdigest()


def _raw_size(row: Sequence[Any]) -> int:
    """About the bytes one row read holds: its strings' and blobs' lengths, eight for any other value."""
    return sum(len(value) if isinstance(value, (str, bytes, bytearray, memoryview)) else 8 for value in row)


class _Budget:
    """
    The caps of one reply, counted row by row as the rows arrive.

    Each row kept is sized as JSON when it is read, so a result over
    :data:`MAX_RESULT_BYTES` fails at the row that passes it and nothing
    more is read; with ``count_rows`` the row past :data:`MAX_ROWS` fails the
    same way. :meth:`batch` says how many rows the next fetch may take:
    every row read, kept or left out, is seen by :meth:`saw`, and once one
    passes :data:`FETCH_ROW_THRESHOLD` every fetch takes one row. On Postgres
    the server bounds the bytes sent (:meth:`_PgStore.stream`), so the batch
    rule decides round trips, not memory.
    """

    def __init__(self, count_rows: bool) -> None:
        """Start empty (``[]``: two bytes)."""
        self.count_rows = count_rows
        self.rows = 0
        self.size = 2
        self.read = 0
        self.large = False

    def saw(self, row: Sequence[Any]) -> None:
        """Note one row read from the database, whether it is kept or left out."""
        self.read += 1
        if not self.large and _raw_size(row) > FETCH_ROW_THRESHOLD:
            self.large = True

    def add(self, item: Any) -> None:
        """
        Count one row kept.

        Raises:
            DoorQueryFailure: The rows passed a cap (``overflow``).
        """
        self.rows += 1
        if self.count_rows and self.rows > MAX_ROWS:
            raise DoorQueryFailure(KIND_OVERFLOW, f'the result is over the vector door cap of {MAX_ROWS} rows')
        self.size += len(json.dumps(item, default=str, separators=(',', ':')).encode('utf-8')) + 1
        if self.size > MAX_RESULT_BYTES:
            raise DoorQueryFailure(KIND_OVERFLOW, f'the result is over the vector door cap of {MAX_RESULT_BYTES} bytes')

    def batch(self) -> int:
        """
        Rows the next fetch may take, bounded in bytes.

        One until a row was read, and one for good once a row read passed
        :data:`FETCH_ROW_THRESHOLD`; otherwise as many rows of that size as the
        room left under :data:`MAX_RESULT_BYTES` holds, at most
        :data:`FETCH_BATCH` (rows left out, a search's under
        ``MIN_SIMILARITY_SCORE``, use no room, so they never cost a round trip
        each). With ``count_rows``, never more than up to the row past :data:`MAX_ROWS`.
        """
        if not self.read or self.large:
            wanted = 1
        else:
            wanted = min(FETCH_BATCH, (MAX_RESULT_BYTES - self.size) // FETCH_ROW_THRESHOLD)
        if self.count_rows:
            wanted = min(wanted, MAX_ROWS + 1 - self.rows)
        return max(1, wanted)


def _close_quietly(cursor: Any) -> None:
    """Close a cursor, swallowing whatever the close raises (a failed transaction's own error is the one raised)."""
    try:
        cursor.close()
    except Exception as caught:  # noqa: BLE001 - the cursor is gone either way
        forget_frames(caught)
        pass


#: A number bound to SQLite that it cannot hold (a filter's whole number past 64 bits): the caller's argument.
_TOO_LARGE = 'a number in the arguments is larger than a 64-bit integer'


def _sqlite_words(exc: BaseException) -> str:
    """SQLite's own message, its first line only (it never holds the statement)."""
    text = str(exc)
    return text.splitlines()[0] if text else 'database error'


def _timeout_message() -> str:
    """The words of an operation past :data:`MAX_VECTOR_TIMEOUT`, on both dialects: they name the limit."""
    return f'the vector operation ran over its limit of {MAX_VECTOR_TIMEOUT:g} s (MAX_VECTOR_TIMEOUT) and was stopped'


#: Added to the timeout's words when a cancel (Backend.cancel) closed the connection under the handle's own transaction.
CANCELLED_IN_TRANSACTION = 'its connection was closed, which ended the vector transaction'


def _waited_failure(failure: BaseException, limit: Optional[str]) -> BaseException:
    """
    An operation's timeout, told as the memory refusal it is when its rows had waited for the byte pool (``memory`` rule 3).

    A ``timeout`` or ``aborted`` in the timeout's words (:func:`_timeout_message`)
    that is not a memory refusal already becomes one (class ``memory``) of
    the same kind: the words of the limit that held the wait, then the
    timeout's own words, which still say what became of the transaction
    (:func:`~.pg_gate.waited_words`). One that never waited keeps them exactly.

    Args:
        failure: What the operation raised, or its timeout.
        limit: The limit that held its wait (``_PgStore.pool_wait_limit``); None when it never waited.

    Returns:
        ``failure`` itself, or the memory refusal.
    """
    stopped = _timeout_message()
    if (
        limit is None
        or not isinstance(failure, DoorQueryFailure)
        or isinstance(failure, DoorMemoryFailure)
        or failure.kind not in (KIND_TIMEOUT, KIND_ABORTED)
        or stopped not in str(failure)
    ):
        return failure
    return DoorMemoryFailure(failure.kind, str(failure).replace(stopped, waited_words('vector', limit, stopped), 1))


def _operation() -> Operation:
    """A vector operation's clock: bounded by :data:`MAX_VECTOR_TIMEOUT` as a whole (read when it starts)."""
    return Operation(lambda seconds: _timeout_message(), lambda: MAX_VECTOR_TIMEOUT)


class _BoundedCursor:
    """
    A psycopg2 cursor each of whose statements is first bounded by the operation's time left (Backend.cancel).

    ``execute`` sends the bound and the statement in one simple-query string,
    ``SET LOCAL statement_timeout = <ms>; <statement>``: one round trip, as
    before the bound (an upsert's INSERTs are not doubled). psycopg2 binds
    the values client-side into the string, and the cursor holds the last
    statement's result (its rows, ``rowcount`` and ``description``). The
    prefix is digits and words only, so it changes nothing of how the
    statement's own ``%`` are read. :meth:`bound` sends the bound alone, only
    where the statement cannot carry it: a server-side cursor's DECLARE and
    FETCH (psycopg2 writes those itself) and the COMMIT (``connection.commit``).
    Everything else is the cursor's own.

    The message that opens the transaction starts with the session reset
    (``opening_reset``: a search_path an earlier client set would send an
    unqualified collection name elsewhere) and, like the bound before its
    COMMIT, carries :data:`~ai.common.database.statements.SESSION_CLEAR` after
    the bound: what an earlier client of the pooled server connection
    made is never seen by the operation (a temporary table named as a
    collection would shadow it), and nothing the operation made stays after
    it. No round trip more.
    """

    def __init__(self, cursor: Any, op: Operation, gate: Optional[Gate] = None) -> None:
        """Wrap ``cursor``, bounded by ``op``; ``gate``'s flag is checked after each statement."""
        self._cursor = cursor
        self._op = op
        self._gate = gate

    def bound(self, *, commit: bool = False) -> None:
        """
        Bound the next statement by the operation's time left.

        When it opens the transaction the same message resets the session's
        settings before the bound and clears its objects after it; with
        ``commit``, the clear follows the bound before the COMMIT.
        Never before a FETCH: the clear would close the cursor read.

        Args:
            commit: The next statement is the COMMIT.

        Raises:
            DoorQueryFailure: The operation's time is over or it was cancelled (``timeout``); nothing is sent.
        """
        conn = getattr(self._cursor, 'connection', None)
        bound = PG_SQL['set_statement_timeout']
        if opens_transaction(conn):
            text = f'{opening_reset(conn)}; {bound}; {SESSION_CLEAR}'
        elif commit and commits_cleared(conn):
            text = f'{bound}; {SESSION_CLEAR}'
        else:
            text = bound
        self._cursor.execute(text, (self._op.left_ms(),))

    def execute(self, statement: str, params: Any = None) -> None:
        """
        Send one statement after the bound of the operation's time left, in the same round trip.

        The cursor holds the statement's whole result once it returns, so the
        PostgreSQL gate's flag is read then, before any row. A statement
        that opens the transaction has the session's settings reset before
        its bound and its objects cleared between its bound and itself, in the
        same message: before a SAVEPOINT too, so no rollback to it
        undoes either.

        Raises:
            DoorQueryFailure: The operation's time is over or it was cancelled (``timeout``); nothing is sent.
                Its rows passed the gate's budget (``overflow``) or waited for the byte pool past the deadline
                (``timeout``).
        """
        prefix = BOUND_PREFIX.format(ms=self._op.left_ms())
        conn = getattr(self._cursor, 'connection', None)
        if opens_transaction(conn):
            prefix = f'{opening_reset(conn)}; {prefix}{SESSION_CLEAR}; '
        self._cursor.execute(f'{prefix}{statement}', params)
        gate_check(self._gate, _over_cap, door='vector')

    def __getattr__(self, name: str) -> Any:
        """The cursor's own ``fetchone``, ``rowcount``, ``description`` and the rest."""
        return getattr(self._cursor, name)


def _over_cap() -> DoorQueryFailure:
    """The overflow of a result past :data:`MAX_RESULT_BYTES`, in the door's own words."""
    return DoorQueryFailure(KIND_OVERFLOW, f'the result is over the vector door cap of {MAX_RESULT_BYTES} bytes')


#: Turns one stored row (column name to value) into what the reply keeps, or None to leave it out.
Convert = Callable[[Dict[str, Any]], Optional[Any]]


class _Shape(NamedTuple):
    """
    What the server-side byte guard of a Postgres read needs of its statement (``byte_guard``).

    The SQLite store reads one row at a time and ignores it.
    """

    #: The statement's output columns the reader uses, in order: the only ones sent, and the ones counted.
    columns: Tuple[str, ...]
    #: A condition on those columns: a row failing it is neither sent nor counted (a row the reader leaves out).
    keep: Optional[str] = None
    #: True: the cap bounds the whole result (rows kept). False: each row alone (``render``, which keeps none whole).
    running: bool = True


#: ``list_documents``'s columns as Postgres names them (``objectId``, ``MIN(parent)``, ``COUNT(*)``).
_LIST_SHAPE = _Shape(('objectId', 'min', 'count'))

#: ``get_paths``'s columns.
_PATHS_SHAPE = _Shape(('parent', 'objectId'))

#: ``render_page``'s columns. A page keeps no row whole: it slices its piece out of each covered chunk as it
#: arrives, and every chunk inside the page is within it (at most :data:`RENDER_PAGE_CHARS` characters), so only
#: the first and the last covered chunk can be large (an uncovered chunk's content is NULL). Each row is held to
#: the cap alone: a covered chunk over it arrives as NULLs and the flag and is refused, so what a page receives is
#: at most two rows of the cap and its own few MB; and a page past many small chunks is never cut by a running
#: total. ``n_rows`` and ``digest`` are the object's version, the same on every row.
_RENDER_SHAPE = _Shape(('chunk_id', 'len', 'pos_end', 'total', 'content', 'n_rows', 'digest'), running=False)


def _guard_suffix() -> str:
    """A fresh random suffix for one read's internal column names, so no column of a collection can be called them."""
    return secrets.token_hex(4)


def _search_keep(metric: str, floor: float = MIN_SIMILARITY_SCORE) -> str:
    """
    The rows a search keeps, in SQL (``_convertToDocs``): a finite distance whose score is at least ``floor``.

    The search's ``hit`` checks the same again; on the server it keeps the
    rows it leaves out from being sent or counted against the cap. A hybrid
    search cuts its meaning list here, at its own floor (a finite float, so
    its ``repr`` is a number's text).
    """
    # pg_catalog's operators, each comparison parenthesised: the OPERATOR() form has generic precedence
    return (
        f"(distance {_op('<')} 'Infinity'::pg_catalog.float8) AND (({_PG_SCORE[metric]}) {_op('>=')} "
        f"'{float(floor)!r}'::pg_catalog.float8)"
    )


# ==== The dialects ===========================================================


class _Store:
    """
    One dialect's statements over one connection.

    Subclasses give the connection, the transaction around one operation,
    the placeholders and the few statements that differ in shape. Every
    method that takes ``cur`` runs inside :meth:`transaction`.
    """

    dialect = ''
    sql: Dict[str, str] = {}
    ph = '%s'

    def __init__(self, url: str, slot_key: str = '', op: Optional[Operation] = None) -> None:
        """
        Keep the URL; connect on the first operation.

        Args:
            url: The target's URL.
            slot_key: What its transaction slots (C13) are counted by (Target.slot_key: the binding).
            op: The backend's operation clock (its deadline and cancel); a store used on its own has its own,
                which bounds each statement by :data:`MAX_VECTOR_TIMEOUT`.
        """
        self._url = url
        self._conn: Any = None
        self._slot_key = slot_key
        self._op = op if op is not None else _operation()
        # The handle's own transaction (begin): open, and aborted by a failure inside it
        self._outer = False
        self._aborted = False
        # The largest row the running operation received whole: libpq's input buffer keeps that
        # size until the connection closes. Outside the handle's transaction a connection that received one past
        # DROP_CONNECTION_AFTER_ROW_BYTES is dropped at the operation's end; inside it, the buffer stays counted
        # in the byte pool (``_retained``) until the transaction ends, and then the connection goes
        self._largest = 0
        self._retained: Optional[Charge] = None

    # ---- connection -----------------------------------------------------

    def _connect(self) -> Any:
        """Open the connection (a subclass's)."""
        raise NotImplementedError

    def _attach(self, conn: Any) -> None:
        """Name the new connection to the operation clock: what a cancel reaches (a subclass's)."""

    def begin_op(self) -> None:
        """An operation starts on the store (a subclass's: the PostgreSQL gate's bounds for it)."""

    def end_op(self) -> None:
        """An operation has ended on the store (a subclass's: its reservation in the byte pool goes back)."""

    def pool_wait_limit(self) -> Optional[str]:
        """The limit that held the operation's wait in the byte pool, None when it never waited (a subclass's: none here)."""
        return None

    def hand_reply(self, size: int, top_up: bool) -> Optional[Charge]:
        """The reply's charge, counted until its frame is written: none without a gate (a subclass's)."""
        return None

    def start_rows(self) -> None:
        """An operation starts: no row received yet."""
        self._largest = 0

    def note_received(self, size: int) -> None:
        """Note a row's wire size as it arrives, before anything can refuse it: libpq received it either way."""
        if size > self._largest:
            self._largest = size

    def received_largest(self) -> int:
        """
        The largest message the connection's libpq received: the door's own note here (a subclass's: its gate's too).

        The note (:meth:`note_received`) is a lower bound from the rows the
        door read; a connection through the PostgreSQL gate has the gate's
        exact count beside it.
        """
        return self._largest

    def received_large(self) -> bool:
        """Whether the connection holds a buffer grown past DROP_CONNECTION_AFTER_ROW_BYTES (this operation or the transaction's)."""
        return self.received_largest() >= DROP_CONNECTION_AFTER_ROW_BYTES or self._retained is not None

    def keep_retained(self) -> None:
        """
        Inside the handle's transaction, keep the connection's grown buffer counted until the transaction ends.

        Called at an operation's end when it received a row past DROP_CONNECTION_AFTER_ROW_BYTES and the
        handle's transaction stays open: the connection cannot be dropped without ending it. The buffer is one
        allocation of the largest row's size (:func:`~.backend.retained_buffer`), whatever the transaction
        reads after: counted once, at its largest. A store with no byte pool (SQLite: no libpq) counts nothing.

        Raises:
            PoolWaitFailure: The pool cannot count it: the caller drops the connection, which ends the transaction.
        """

    def connection(self) -> Any:
        """The open connection, connecting first when there is none."""
        if self._conn is None:
            self._conn = self._connect()
            self._attach(self._conn)
        return self._conn

    def drop_connection(self) -> None:
        """
        Close and forget the connection; the next operation reconnects. Never raises.

        Closing rolls back whatever transaction the connection held, so the
        handle's own transaction ends here too and its slot is given back.
        The close waits out a cancel in flight (``close_connection``).
        """
        conn, self._conn = self._conn, None
        if conn is not None:
            close_connection(self._op, conn)
        self._end_outer()
        # The connection and its buffer are gone: what counted the buffer goes back after them
        self._largest = 0
        retained, self._retained = self._retained, None
        if retained is not None:
            retained.release()

    @contextmanager
    def transaction(self, write: bool) -> Iterator[Any]:
        """
        Yield a cursor whose statements commit together, or not at all (a subclass's).

        Inside the handle's own transaction (:meth:`begin`) the operation runs
        in a savepoint of it instead and commits nothing.
        """
        raise NotImplementedError
        yield  # pragma: no cover

    # ---- the handle's own transaction -----------------------------------------

    @property
    def in_transaction(self) -> bool:
        """Whether the handle's own transaction is open (aborted or not)."""
        return self._outer

    def _end_outer(self) -> None:
        """Forget the handle's own transaction and give its slot back; nothing happens when none is open."""
        if self._outer:
            self._outer = False
            self._aborted = False
            _give_slot(self._slot_key)

    def _open_outer(self) -> None:
        """Start the handle's own transaction on the connection (a subclass's)."""
        raise NotImplementedError

    def _commit_outer(self) -> None:
        """Commit the handle's own transaction (a subclass's)."""
        raise NotImplementedError

    def _rollback_outer(self) -> None:
        """Roll back the handle's own transaction (a subclass's); a connection that cannot is dropped."""
        raise NotImplementedError

    def _is_lost(self, exc: BaseException) -> bool:
        """Whether a failure means the connection is gone (a subclass's)."""
        raise NotImplementedError

    def begin(self) -> None:
        """
        Open the handle's own transaction, taking one of the target's slots (C13, shared with the database door).

        Raises:
            DoorRefusal: One is already open, or the target's slots are all taken.
            DoorQueryFailure: The database refused to begin (the slot is given back).
        """
        if self._outer:
            raise DoorRefusal(TRANSACTION_ALREADY_OPEN)
        # C13 per binding, as the database door counts it: past the bound, busy (retryable), never a refusal
        take_transaction_slot(self._slot_key)
        try:
            self._open_outer()
        except BaseException:
            _give_slot(self._slot_key)
            raise
        self._outer = True
        self._aborted = False

    def commit(self) -> None:
        """
        Commit the handle's own transaction; however it ends, its slot is given back.

        Raises:
            DoorQueryFailure: None is open (``no_transaction``); it was aborted,
                so it is rolled back instead (``aborted_commit``); the connection
                was lost at the commit (``lost``); the database refused the
                commit and rolled back (``not_committed``).
        """
        if not self._outer:
            raise DoorQueryFailure(KIND_NO_TRANSACTION, NO_TRANSACTION_OPEN)
        if self._aborted:
            self._rollback_outer()
            self._end_outer()
            raise DoorQueryFailure(KIND_ABORTED_COMMIT, ABORTED_COMMIT)
        try:
            self._commit_outer()
        except Exception as exc:  # noqa: BLE001 - every commit failure ends the transaction
            lost = self._is_lost(exc)
            if lost:
                self.drop_connection()
            else:
                self._rollback_outer()
            self._end_outer()
            raise DoorQueryFailure(KIND_LOST if lost else KIND_NOT_COMMITTED, LOST if lost else NOT_COMMITTED) from None
        self._end_outer()

    def rollback(self) -> None:
        """
        Roll back the handle's own transaction (aborted or not) and give its slot back.

        Raises:
            DoorQueryFailure: None is open (``no_transaction``).
        """
        if not self._outer:
            raise DoorQueryFailure(KIND_NO_TRANSACTION, NO_TRANSACTION_OPEN)
        self._rollback_outer()
        self._end_outer()

    # ---- statements -----------------------------------------------------

    def format(self, key: str, collection: str, **parts: Any) -> str:
        """A statement with the validated collection's table (:func:`pg_relation` on PostgreSQL) and fixed parts put in."""
        return self.sql[key].format(collection=self.relation(collection), **parts)

    def relation(self, collection: str) -> str:
        """The validated collection's table as this dialect's statements name it (:func:`pg_relation` on PostgreSQL)."""
        return pg_relation(collection) if self.sql is PG_SQL else collection

    def stream(self, cur: Any, statement: str, params: Any, budget: _Budget, shape: _Shape) -> Iterator[Dict[str, Any]]:
        """
        Run a statement and yield its rows as they are read, ``{column: value}`` by the names the database reports.

        The one bounded reader every row read goes through. SQLite
        steps one row per fetch, so no row is read before the one before it
        was used, and no value is longer than :data:`SQLITE_MAX_LENGTH`; it
        ignores ``shape``. The Postgres store bounds the result's bytes on the
        server by ``shape`` and reads through a server-side cursor
        (:meth:`_PgStore.stream`). Each row is passed to ``budget.saw``
        before it is yielded. Close the iterator when stopping early
        (``contextlib.closing``): the Postgres cursor is closed then.
        """
        cur.execute(statement, params)
        names = [column[0] for column in cur.description or ()]
        while True:
            row = cur.fetchone()
            if row is None:
                return
            budget.saw(row)
            yield dict(zip(names, row))

    def rows(
        self, cur: Any, statement: str, params: Any, convert: Convert, shape: _Shape, *, count_rows: bool = True
    ) -> List[Any]:
        """
        Run a statement and read its rows through :meth:`stream`, each counted against the caps as it arrives.

        Args:
            cur: The operation's cursor.
            statement: The statement.
            params: Its values.
            convert: Turns a row (``{column: value}``, by the names the
                database reports) into what the reply keeps; None leaves it out.
            shape: The statement's columns, for the server's byte guard (Postgres).
            count_rows: Whether a row past :data:`MAX_ROWS` is an overflow here
                (a search counts its rows after its ``minScore``).

        Returns:
            What ``convert`` kept, in order.

        Raises:
            DoorQueryFailure: The rows kept passed a cap (``overflow``).
        """
        budget = _Budget(count_rows)
        kept: List[Any] = []
        with closing(self.stream(cur, statement, params, budget, shape)) as records:
            for record in records:
                item = convert(record)
                if item is not None:
                    budget.add(item)
                    kept.append(item)
        return kept

    def where(self, doc_filter: DocFilter) -> Tuple[str, list]:
        """
        A ``DocFilter`` as a WHERE clause and its values (``rocketride_vector``'s ``_convertFilter``).

        Returns ``('', [])`` for no clause, else ``('WHERE ...', values)``.
        ``isDeleted`` None or False reads live rows only; True reads both.
        """
        ph = self.ph
        clauses: List[str] = []
        params: list = []
        if doc_filter.nodeId is not None:
            clauses.append(f'nodeId = {ph}')
            params.append(doc_filter.nodeId)
        if doc_filter.isTable is not None:
            clauses.append(f'isTable = {ph}')
            params.append(doc_filter.isTable)
        if doc_filter.tableIds is not None:
            clauses.append(self.any_of('tableId'))
            params.append(self.array(doc_filter.tableIds))
        if doc_filter.parent is not None:
            clauses.append(f'parent = {ph}')
            params.append(doc_filter.parent)
        if doc_filter.parents is not None:
            clauses.append(self.any_of('parent'))
            params.append(self.array(doc_filter.parents))
        if doc_filter.permissions is not None:
            clauses.append(self.any_of('permissionId'))
            params.append(self.array(doc_filter.permissions))
        if doc_filter.objectIds is not None:
            clauses.append(self.any_of('objectId'))
            params.append(self.array(doc_filter.objectIds))
        if doc_filter.isDeleted is None or not doc_filter.isDeleted:
            clauses.append(f'isDeleted = {ph}')
            params.append(False)
        if doc_filter.chunkIds is not None:
            clauses.append(self.any_of('chunkId'))
            params.append(self.array(doc_filter.chunkIds))
        if doc_filter.minChunkId is not None:
            clauses.append(f'chunkId >= {ph}')
            params.append(doc_filter.minChunkId)
        if doc_filter.maxChunkId is not None:
            clauses.append(f'chunkId <= {ph}')
            params.append(doc_filter.maxChunkId)
        if not clauses:
            return '', []
        return 'WHERE ' + ' AND '.join(clauses), params

    def any_of(self, column: str) -> str:
        """``column`` is one of a bound list."""
        return f'{column} = ANY({self.ph})'

    def array(self, values: Sequence[Any]) -> Any:
        """A list as the value ``any_of`` binds."""
        return list(values)

    def embedding_value(self, vector: np.ndarray) -> Any:
        """An embedding as the value its column binds (a subclass's)."""
        raise NotImplementedError

    def exists(self, cur: Any, collection: str) -> bool:
        """Whether the collection's table exists (an unquoted name folds to lower case)."""
        cur.execute(self.sql['check_collection_exists'], (collection.lower(),))
        return bool(cur.fetchone()[0])

    def control(self, cur: Any, collection: str) -> Tuple[int, str]:
        """
        The collection's vector size and model name, from its setup record.

        Raises:
            DoorRefusal: There is not exactly one setup record (``_checkCollectionExists``'s rule).
        """
        cur.execute(self.format('control_row', collection), (CONTROL_OBJECT_ID,))
        rows = cur.fetchall()
        if len(rows) != 1:
            found = 'more than one' if len(rows) > 1 else '0'
            raise DoorRefusal(
                f'Collection setup record is missing or invalid (found {found}, expected 1). '
                'Choose a new collection or table name.'
            )
        dims, model = rows[0]
        return int(dims or 0), model or ''

    def setup(self, cur: Any, collection: str) -> Tuple[int, str, int]:
        """
        A read's view of the setup record: the first one's vector size and model, and how many there are.

        Never raises for their number. Before the door only a write checked
        for exactly one (``_checkCollectionExists``); every read of
        ``rocketride_vector`` asked ``pg_tables`` alone, so a collection with
        two setup records (the old creation race) or none was still read,
        deleted from and counted. :meth:`control` keeps the write's rule.

        Returns:
            ``(dims, model, setup_rows)``; ``(0, '', 0)`` with none.
        """
        cur.execute(self.format('setup_record', collection), (CONTROL_OBJECT_ID,))
        row = cur.fetchone()
        if not row:
            return 0, '', 0
        dims, model, setup_rows = row
        return int(dims or 0), model or '', int(setup_rows)

    def count(self, cur: Any, collection: str) -> int:
        """Every row of the collection, its setup record and deleted rows included (``count_documents``)."""
        cur.execute(self.format('count_documents', collection))
        return int(cur.fetchone()[0])

    def check_shape(self, cur: Any, collection: str, doing: str) -> None:
        """
        Refuse a table that is not shaped like a collection: one that lacks a column a collection has.

        The vector door reaches tables by name in the database every door of
        the scope shares, so ``drop`` or ``info count`` could name a table the
        database door made. Only the columns are
        read: a collection whose setup record is missing or doubled still has
        them, and still drops, as ``rocketride_vector`` dropped it.

        Args:
            cur: The open cursor.
            collection: The validated collection name, which exists.
            doing: What would be done, for the words (``drop``, ``count``).

        Raises:
            DoorRefusal: A column of :data:`COLLECTION_COLUMNS` is missing.
        """
        cur.execute(self.sql['collection_columns'], (self.relation(collection),))
        have = {str(row[0]).lower() for row in cur.fetchall()}
        missing = [name for name in COLLECTION_COLUMNS if name.lower() not in have]
        if missing:
            raise DoorRefusal(
                f'the table {collection} is not a vector collection (it has no {", ".join(missing)} '
                f'column{"s" if len(missing) > 1 else ""}), so the vector door will not {doing} it; '
                'a table of your own is reached through the database door'
            )

    def has_keywords(self, cur: Any, collection: str) -> bool:
        """Whether the collection has the keyword column a collection made with ``keywords`` has."""
        cur.execute(self.sql['collection_columns'], (self.relation(collection),))
        return any(str(row[0]).lower() == KEYWORDS_COLUMN for row in cur.fetchall())

    def insert(self, cur: Any, collection: str, rows: Sequence[Dict[str, Any]]) -> None:
        """Insert rows of :data:`CHUNK_COLUMNS`, one statement each (``addChunks``)."""
        statement = self.format(
            'insert_chunk',
            collection,
            columns=', '.join(CHUNK_COLUMNS),
            placeholders=', '.join([self.ph] * len(CHUNK_COLUMNS)),
        )
        for row in rows:
            values = [row[column] for column in CHUNK_COLUMNS[:-1]]
            values.append(self.embedding_value(row['embedding']))
            cur.execute(statement, values)

    def delete_objects(self, cur: Any, collection: str, object_ids: List[str]) -> int:
        """Delete every chunk of the objects named; the rows deleted."""
        cur.execute(self.format('delete_by_object_ids', collection), (self.array(object_ids),))
        return max(cur.rowcount, 0)

    def mark(self, cur: Any, collection: str, object_ids: List[str], deleted: bool) -> int:
        """Set isDeleted on every chunk of the objects named; the rows matched."""
        key = 'mark_deleted' if deleted else 'mark_active'
        cur.execute(self.format(key, collection), (self.array(object_ids),))
        return max(cur.rowcount, 0)

    def keyword(
        self, cur: Any, collection: str, text: str, doc_filter: DocFilter, limit: int, offset: int, out: _RowOut
    ) -> List[Dict[str, Any]]:
        """Rows whose content holds ``text`` (``searchKeyword``), by objectId, chunkId and id, one page."""
        where_sql, params = self.where(doc_filter)
        where_clause = ('AND ' + where_sql.split('WHERE ', 1)[1]) if where_sql else ''
        # search_keyword is written LIMIT ... OFFSET in both dialects.
        return self.rows(
            cur,
            self.format('search_keyword', collection, where_clause=where_clause),
            [f'%{text}%'] + params + [limit, offset],
            out,
            _Shape(out.columns),
        )

    def get(
        self, cur: Any, collection: str, doc_filter: DocFilter, limit: int, offset: int, out: _RowOut
    ) -> List[Dict[str, Any]]:
        """Rows matching the filter, by objectId, chunkId and id (``get``)."""
        where_sql, params = self.where(doc_filter)
        # get_documents is written LIMIT ... OFFSET in both dialects.
        return self.rows(
            cur,
            self.format('get_documents', collection, where_clause=where_sql),
            params + [limit, offset],
            out,
            _Shape(out.columns),
        )

    def offset_limit(self, params: list, offset: int, limit: int) -> list:
        """The page values of ``get_paths`` and ``list_documents``: Postgres writes them ``OFFSET ... LIMIT``."""
        return params + [offset, limit]

    def listing_where(self, parent: Optional[str], deleted: bool) -> Tuple[str, list]:
        """``_listingFilter``: one state of chunks, never the setup record, optionally one parent."""
        clauses = [f'isDeleted = {self.ph}', f'objectId <> {self.ph}']
        params: list = [bool(deleted), CONTROL_OBJECT_ID]
        if parent is not None:
            clauses.append(f'parent = {self.ph}')
            params.append(parent)
        return ' AND '.join(clauses), params

    def list(
        self, cur: Any, collection: str, parent: Optional[str], deleted: bool, offset: int, limit: int
    ) -> Tuple[List[Dict[str, Any]], int]:
        """
        ``listDocuments`` and ``countDocuments``: one item per object, and how many there are.

        The items are read through :meth:`rows`: before it a plain
        cursor's ``fetchall`` let libpq hold every row of the page, each
        objectId and parent of any size.
        """
        where_sql, params = self.listing_where(parent, deleted)

        def item(record: Dict[str, Any]) -> Dict[str, Any]:
            object_id, parent_path, count = record.values()
            return {'objectId': object_id, 'parent': parent_path, 'chunks': int(count)}

        items = self.rows(
            cur,
            self.format('list_documents', collection, where_clause=where_sql),
            self.offset_limit(params, offset, limit),
            item,
            _LIST_SHAPE,
        )
        cur.execute(self.format('count_listed_documents', collection, where_clause=where_sql), params)
        return items, int(cur.fetchone()[0])

    def paths_where(self, parent: Optional[str]) -> Tuple[str, list]:
        """``getPaths``'s filter: never a deleted row (so never the setup record), optionally one parent."""
        clauses = ['isDeleted = FALSE']
        params: list = []
        if parent is not None:
            clauses.append(f'parent = {self.ph}')
            params.append(parent)
        return ' AND '.join(clauses), params

    def paths(self, cur: Any, collection: str, parent: Optional[str], offset: int, limit: int) -> List[Any]:
        """
        One ``(parent, objectId)`` per distinct parent, the first object under it (``getPaths``).

        Read through :meth:`rows`, as ``list`` is.
        """
        where_sql, params = self.paths_where(parent)
        return self.rows(
            cur,
            self.format('get_paths', collection, where_clause=where_sql),
            self.offset_limit(params, offset, limit),
            lambda record: tuple(record.values()),
            _PATHS_SHAPE,
        )

    def render(self, cur: Any, collection: str, object_id: str, offset: int, length: int) -> Tuple[str, int, str]:
        """
        One page of the object's content, its chunks joined in chunkId order (``render``), its length and version.

        The text is ``render``'s: the chunks of one chunkId window, ``[0,
        RENDER_WINDOW)``, joined in chunkId order, a NULL content as ``''``;
        a repeated chunkId keeps one row, its highest id (``render``'s dict
        kept whichever the database sent last). Lengths count characters
        (Unicode code points).

        It is never built whole. ``render_page`` sends only the
        chunks the page covers, each with where its text ends in the whole,
        its length, the whole's length and its content, and the last chunk
        (its content NULL unless the page covers it), so the whole's length is
        known even past the end. The rows are read through :meth:`stream`, the
        page is built from them as they arrive, and the reading stops at the
        chunk that fills the page: a page reads its own chunks' content and
        no other.

        The version is the rows' own, ``"<row count>.<digest>"`` of the rows
        the statement reads (the digest is of every row's id and content, see
        ``render_page``), of the same snapshot as the text; an object with no
        rows is :data:`EMPTY_RENDER_VERSION`.

        Args:
            cur: The operation's cursor.
            collection: The collection.
            object_id: The object.
            offset: The page's first character.
            length: The page's characters at most.

        Returns:
            The page's text, the whole text's length and the object's version.
        """
        end = offset + length
        pieces: List[str] = []
        total = 0
        version = EMPTY_RENDER_VERSION
        statement = self.format('render_page', collection)
        # In the statement's order: the page, the count's window, the digest's window, the rows' window, the page
        window = (object_id, 0, RENDER_WINDOW)
        params = (offset, end, *window, *window, *window, offset, end)
        with closing(self.stream(cur, statement, params, _Budget(count_rows=False), _RENDER_SHAPE)) as chunks:
            for chunk in chunks:
                total = int(chunk['total'] or 0)
                version = f'{int(chunk["n_rows"] or 0)}.{chunk["digest"]}'
                if offset >= total:
                    break
                ends = int(chunk['pos_end'] or 0)
                starts = ends - int(chunk['len'] or 0)
                if ends > offset:
                    pieces.append((chunk['content'] or '')[max(0, offset - starts) : end - starts])
                if ends >= end:
                    break
        return ''.join(pieces), total, version

    def render_version(self, cur: Any, collection: str, object_id: str) -> str:
        """
        The object's version as :meth:`render` answers it, read alone: no content is sent.

        Args:
            cur: The operation's cursor.
            collection: The collection.
            object_id: The object.

        Returns:
            ``"<row count>.<digest>"``, or :data:`EMPTY_RENDER_VERSION` for an object with no rows.
        """
        window = (object_id, 0, RENDER_WINDOW)
        cur.execute(self.format('render_version', collection), window + window)
        n_rows, digest = cur.fetchone()
        return f'{int(n_rows)}.{digest}' if n_rows else EMPTY_RENDER_VERSION

    def drop(self, cur: Any, collection: str) -> None:
        """Drop the collection's table (its index goes with it)."""
        cur.execute(self.format('drop_collection', collection))

    # ---- dialect-specific -------------------------------------------------

    def lock(self, cur: Any, collection: str) -> None:
        """Keep two ensures of one collection apart (a subclass's)."""

    def create(
        self, cur: Any, collection: str, dims: int, metric: str, m: int, ef_construction: int, keywords: bool
    ) -> None:
        """Create the collection's table and what scores it, with its keyword index when asked (a subclass's)."""
        raise NotImplementedError

    def recorded_metric(self, cur: Any, collection: str) -> Optional[str]:
        """The metric the collection records, or None (a subclass's)."""
        raise NotImplementedError

    def search(
        self,
        cur: Any,
        collection: str,
        query: np.ndarray,
        metric: str,
        doc_filter: DocFilter,
        limit: Optional[int],
        retry_below: Optional[float],
        ef_search: Optional[int],
        out: _RowOut,
    ) -> List[Dict[str, Any]]:
        """
        Rows nearest the query scoring at least ``MIN_SIMILARITY_SCORE``, nearest first (a subclass's).

        Each is ``out``'s wire row plus its ``distance`` and ``score``.
        """
        raise NotImplementedError

    def hybrid(
        self,
        cur: Any,
        collection: str,
        text: str,
        query: np.ndarray,
        metric: str,
        doc_filter: DocFilter,
        limit: int,
        floor: float,
        ef_search: Optional[int],
        out: _RowOut,
        ranking: str = DEFAULT_HYBRID_RANKING,
    ) -> List[Dict[str, Any]]:
        """Ranked hybrid search (:meth:`_PgStore.hybrid`): only PostgreSQL keeps a keyword index."""
        raise DoorRefusal(KEYWORDS_NEED_POSTGRES)


def _pg_vector(vector: np.ndarray) -> str:
    """An embedding as pgvector's text form; every float32 value round-trips exactly."""
    return '[' + ','.join(repr(value) for value in vector.astype(np.float64).tolist()) + ']'


def _libpq_dsn(url: str) -> str:
    """A SQLAlchemy URL as libpq reads it: the driver dropped from the scheme (``postgresql+psycopg2``)."""
    scheme, sep, rest = url.partition('://')
    if sep and '+' in scheme:
        return scheme.split('+', 1)[0] + '://' + rest
    return url


#: What the node is told when its database has no pgvector (the extension's type is missing), and where to fix it.
PGVECTOR_MISSING = (
    "the pgvector extension is not installed in this database, which the vector node needs; the database's "
    'operator installs it (CREATE EXTENSION vector) in that database, then the node works as it is'
)


def _pg_message(exc: Exception) -> str:
    """The server's primary message: never the statement, its values or the connection's details."""
    diag = getattr(exc, 'diag', None)
    primary = getattr(diag, 'message_primary', None) if diag is not None else None
    # The vector extension missing (42704 on the type): what is missing and where it is fixed, not the bare
    # server sentence (no Test at validate, so the first use at run time says it plainly)
    if primary and getattr(exc, 'pgcode', None) == '42704' and '"vector"' in primary:
        return f'{primary}: {PGVECTOR_MISSING}'
    if primary:
        return primary
    if exc.__class__.__name__ in ('OperationalError', 'InterfaceError'):
        return 'the vector database connection was lost'
    return 'the vector database refused the operation'


class _PgStore(_Store):
    """pgvector over psycopg2: ``rocketride_vector``'s statements, one transaction per operation."""

    dialect = 'postgresql'
    sql = PG_SQL
    ph = '%s'

    #: The connect timeout ``rocketride_vector`` used, so an unreachable pooler fails fast.
    CONNECT_TIMEOUT = 3

    def __init__(
        self,
        url: str,
        slot_key: str = '',
        op: Optional[Operation] = None,
        *,
        party: str = '',
        person: str = '',
        owner: str = '',
    ) -> None:
        """
        Keep the URL; connect on the first operation.

        Args:
            url: The target's URL.
            slot_key: What its transaction slots (C13) are counted by.
            op: The backend's operation clock.
            party: The org the connection's reservations in the doors' byte pool count under.
            person: Who the binding acts for, the pool's second party (``Target.person``).
            owner: The pipeline's owner, the pool's third party (``Target.owner``). Each of the
                three empty is the gate's own.
        """
        super().__init__(url, slot_key, op)
        self._iterative_scan: Optional[bool] = None
        # Never the URL: it carries the password
        self._party = party
        self._person = person
        self._owner = owner
        # The connection's PostgreSQL gate: every byte its libpq reads is bounded there
        self._gate: Optional[Gate] = None
        # The reply bytes the running operation keeps so far, what its gate's reservation is settled to
        self._kept = 0
        # The running operation's waits in the byte pool's line, every gate of it together
        self._wait_budget = WaitBudget()

    @staticmethod
    def _driver() -> Any:
        """The psycopg2 module, imported when the first Postgres handle connects."""
        import psycopg2  # noqa: PLC0415 - only a Postgres target needs the driver

        return psycopg2

    def _connect(self) -> Any:
        """
        Connect to the target through the doors' PostgreSQL gate.

        libpq connects to the gate on loopback with a one-time token; the
        gate logs in to the target itself and bounds every message libpq
        reads. libpq's connect timeout covers the gate's whole login.

        Raises:
            DoorConnectFailure: A connect or login failure, in :data:`PG_CONNECT_FAILED`
                (never the driver's text); the listener drops the cached DSN.
                A DSN parameter the gate refuses keeps its own words (``GateRefusal``).
        """
        psycopg2 = self._driver()
        if self._gate is not None:
            self._gate.close()
            self._gate = None
        gate: Optional[Gate] = None
        try:
            gate = _open_gate(
                _libpq_dsn(self._url),
                connect_timeout=self.CONNECT_TIMEOUT,
                party=self._party,
                person=self._person,
                owner=self._owner,
            )
            conn = psycopg2.connect(None, connect_timeout=libpq_timeout(gate), **gate.libpq_params())
        except GateRefusal:
            raise
        except BaseException as exc:
            if gate is not None:
                gate.close()
            if isinstance(exc, (psycopg2.Error, DoorConnectFailure)):
                raise DoorConnectFailure(PG_CONNECT_FAILED) from None
            raise
        conn.autocommit = False
        self._iterative_scan = None
        self._gate = gate
        return conn

    def _attach(self, conn: Any) -> None:
        """
        What a cancel reaches (Backend.cancel): the gate's CancelRequest, then the socket shut and the gate severed.

        A connection with no gate (a test's stand-in) keeps psycopg2's own
        cancel and the socket's shut.
        """
        gate = self._gate
        if gate is None:
            self._op.attach(getattr(conn, 'cancel', None), lambda: shut_socket(conn))
            return
        self._op.attach(gate.cancel, lambda: sever(conn, gate))
        # A gate opened during the operation joins it: the call's budget of waits, its cap and deadline
        self._begin_gate()

    def begin_op(self) -> None:
        """
        Every statement of the operation is held to the cap, its pool waits to the operation's deadline.

        The operation is the handle's call: its pool waits, every statement
        and FETCH of it and its reply's top-up (:meth:`hand_reply`), on every
        gate it uses (one opened during it too), share one budget of
        ``RR_DOORS_POOL_WAIT`` seconds, the call's own
        :class:`~.memory.WaitBudget` (``Gate.begin_operation``, ``memory`` rule 3).
        """
        self._kept = 0
        self._wait_budget = WaitBudget()
        self._begin_gate()

    def _begin_gate(self) -> None:
        """The connection's gate on the running operation: its budget of waits, the cap, its deadline."""
        if self._gate is not None:
            begin = getattr(self._gate, 'begin_operation', None)
            if begin is not None:
                begin(self._wait_budget)
            self._gate.arm_default(MAX_RESULT_BYTES, deadline=self._op.deadline())

    def pool_wait_limit(self) -> Optional[str]:
        """
        The limit that held the operation's waits in the byte pool when they took its timeout (rule 3), else None.

        They took it when they took at least half the operation's time
        (:func:`~.memory.waits_took_timeout`); a shorter wait leaves
        the timeout's own words. Read from the call's budget and its gate
        (``Gate.wait_limit``), the longer, before a cancelled operation's
        connection is dropped (its gate goes with it).
        """
        budget = self._wait_budget
        waited, limit = budget.waited, budget.limit
        if gate_waited(self._gate) > waited:
            waited, limit = gate_waited(self._gate), gate_wait_limit(self._gate)
        if not waits_took_timeout(waited, self._op.seconds):
            return None
        return limit or LIMIT_POOL

    def _settle(self, kept: int) -> None:
        """
        The operation keeps ``kept`` reply bytes so far: its gate's reservation is set down to them.

        Called as each batch of a read's rows is consumed and when the read
        ends; the vector door holds nothing else between batches.
        Nothing without a gate.

        Args:
            kept: The reply bytes the operation keeps, cumulative from its start.
        """
        self._kept = max(self._kept, int(kept))
        if self._gate is not None:
            self._gate.settle(self._kept)

    def received_largest(self) -> int:
        """
        The largest message the connection's libpq received: the gate's exact count, or the door's note when larger.

        The gate counts every message libpq read through it since the
        connection opened (:func:`~.pg_gate.gate_largest`): a plain cursor's
        rows (``setup``, ``control``), a flagged batch's forwarded rows, and a
        value of any type (jsonb, numeric, an array) at its wire size, none of
        which the door's note sees whole. libpq's buffer never shrinks, so the
        connection's whole life is what counts.
        """
        return max(self._largest, gate_largest(self._gate))

    def end_op(self) -> None:
        """The operation's rows are in its reply or refused: its reservation goes back, the default is the cap again."""
        if self._gate is not None:
            self._gate.release()
            self._gate.arm_default(None)

    def hand_reply(self, size: int, top_up: bool) -> Optional[Charge]:
        """
        The reply's bytes moved from the gate's reservation to the reply, counted until its frame is written.

        The reservation holds what the read kept (its rows' reply bytes);
        the reply costs :data:`~.charge.CHARGE_VECTOR` times its JSON while
        it is framed, so the rest is reserved first, waiting in the pool's
        line: for a reply of a page or more (``top_up``), and for any reply
        of a read that kept rows, whatever its size (a reply under a page
        handed over at what the gate held would leave up to 1.25 times its
        size uncounted). A write's reply (no rows read) under a page is handed
        over at what the gate holds: a few hundred bytes, and never refused
        after its commit. A read on a gate the cancel severed (``sever``) gets
        no top-up from its dead holder and is refused, never answered with its
        bytes uncounted.

        Args:
            size: The reply's cost in bytes.
            top_up: Reserve what the gate holds short of ``size`` first.

        Returns:
            The charge; None without a gate or bytes.

        Raises:
            PoolWaitFailure: ``timeout``: the rest waited for the byte pool past its bound.
        """
        gate = self._gate
        hand_over = getattr(gate, 'hand_over', None)
        if gate is None or size <= 0 or hand_over is None:
            return None
        reserve = getattr(gate, 'reserve', None)
        short = size - int(getattr(gate, 'held', 0) or 0)
        top_up = top_up or self._kept > 0
        if top_up and short > 0 and reserve is not None and not reserve(short, self._op.deadline()):
            raise PoolWaitFailure(KIND_TIMEOUT, memory_words('vector', gate_limit(gate), moved=True))
        return hand_over(size)

    def keep_retained(self) -> None:
        """
        The connection's grown buffer counted until the handle's transaction ends, taken through the gate.

        At its largest: a later row as large or smaller adds nothing; a larger one adds the difference. Waits in
        the pool's line within the operation's time, as a reply's top-up does.

        Raises:
            PoolWaitFailure: ``timeout``: the pool could not count it within the operation's time.
        """
        need = retained_buffer(self.received_largest())
        have = self._retained.size if self._retained is not None else 0
        gate = self._gate
        hand_over = getattr(gate, 'hand_over', None)
        if need <= have or gate is None or hand_over is None:
            return
        more = need - have
        short = more - int(getattr(gate, 'held', 0) or 0)
        reserve = getattr(gate, 'reserve', None)
        if short > 0 and reserve is not None and not reserve(short, self._op.deadline()):
            raise PoolWaitFailure(
                KIND_TIMEOUT, f'{memory_words("vector", gate_limit(gate), moved=True)}; {CANCELLED_IN_TRANSACTION}'
            )
        charge = hand_over(more)
        if charge is None:
            return
        if self._retained is None:
            self._retained = charge
        else:
            self._retained.absorb(charge)

    def drop_connection(self) -> None:
        """Close and forget the connection and its gate, and what was learned of its server."""
        super().drop_connection()
        gate, self._gate = self._gate, None
        if gate is not None:
            gate.close()
        self._iterative_scan = None

    def _is_lost(self, exc: BaseException) -> bool:
        """An operational or interface error (but a cancelled statement), or a closed connection: it broke."""
        psycopg2 = self._driver()
        if isinstance(exc, psycopg2.extensions.QueryCanceledError):
            # An OperationalError too, but the connection stays usable
            return bool(getattr(self._conn, 'closed', 0))
        return isinstance(exc, (psycopg2.OperationalError, psycopg2.InterfaceError)) or bool(
            getattr(self._conn, 'closed', 0)
        )

    def _open_outer(self) -> None:
        """Connect: psycopg2 opens the transaction at the first statement (the connection is not autocommit)."""
        self.connection()

    def _commit_outer(self) -> None:
        """Commit on the connection, the COMMIT bounded by the operation's time left, the session cleared before it."""
        conn = self.connection()
        cur = conn.cursor()
        try:
            _BoundedCursor(cur, self._op).bound(commit=True)
        finally:
            _close_quietly(cur)
        conn.commit()

    def _rollback_outer(self) -> None:
        """Roll back on the connection; a connection that cannot is dropped."""
        if self._conn is None:
            return
        try:
            self._conn.rollback()
        except Exception as caught:  # noqa: BLE001 - a connection that cannot roll back is dropped
            forget_frames(caught)
            self.drop_connection()

    @contextmanager
    def transaction(self, write: bool) -> Iterator[Any]:
        """
        Yield a cursor inside one transaction, bounded by the operation's deadline (Backend.cancel).

        The operation as a whole has :data:`MAX_VECTOR_TIMEOUT` from
        its start: every statement it sends, each FETCH and the COMMIT is sent
        after ``SET LOCAL statement_timeout`` of the time left
        (:class:`_BoundedCursor`), and nothing is sent once it is over.

        Commits on success and rolls back on any failure. A connection that
        broke, or that could not be rolled back, is dropped: the next
        operation reconnects.

        Inside the handle's own transaction the operation runs in a savepoint
        and commits nothing. A refusal or a cap of the door's own rolls back
        to the savepoint and the transaction goes on; a database failure
        leaves it aborted, as Postgres does (later operations answer
        ``aborted``, a commit ``aborted_commit``), and a statement over its
        bound, or the deadline passing between two, answers ``aborted``
        itself; a broken connection ends it (``lost``).
        """
        if self._outer and self._aborted:
            raise DoorQueryFailure(KIND_ABORTED, TRANSACTION_ABORTED)
        outer = self._outer
        conn = self.connection()
        psycopg2 = self._driver()
        cur = None
        try:
            cur = conn.cursor()
            bounded = _BoundedCursor(cur, self._op, self._gate)
            if outer:
                bounded.execute(f'SAVEPOINT {_OP_SAVEPOINT}')
            yield bounded
            if outer:
                bounded.execute(f'RELEASE SAVEPOINT {_OP_SAVEPOINT}')
            else:
                bounded.bound(commit=True)
                conn.commit()
        except BaseException as exc:
            if outer:
                self._fail_in_outer(cur, exc)
            try:
                conn.rollback()
            except Exception as caught:  # noqa: BLE001 - a connection that cannot roll back is dropped
                forget_frames(caught)
                self.drop_connection()
            if not isinstance(exc, psycopg2.Error):
                raise
            # A cancelled statement (statement_timeout) leaves the connection
            # usable; any other operational or interface error, or a closed
            # connection, means it broke: the next operation reconnects.
            if isinstance(exc, psycopg2.extensions.QueryCanceledError):
                raise DoorQueryFailure(KIND_TIMEOUT, _timeout_message()) from None
            if isinstance(exc, (psycopg2.OperationalError, psycopg2.InterfaceError)) or getattr(conn, 'closed', 0):
                self.drop_connection()
            raise DoorQueryFailure(KIND_QUERY, _pg_message(exc)) from None
        finally:
            if cur is not None:
                _close_quietly(cur)

    def _fail_in_outer(self, cur: Any, exc: BaseException) -> None:
        """
        An operation failed inside the handle's own transaction: say how, and what is left of the transaction.

        Always raises.
        """
        psycopg2 = self._driver()
        if self._is_lost(exc):
            self.drop_connection()
            raise DoorQueryFailure(KIND_LOST, LOST) from None
        if isinstance(exc, PoolWaitFailure) and exc.kind == KIND_TIMEOUT:
            # The byte pool could not take the rest of rows that had begun to arrive: the transaction
            # is aborted, in the pool's words and still a memory refusal (class memory), never a statement timeout's.
            # One before any row moved (busy) is the door's own refusal below: the savepoint undoes this operation
            # alone and the transaction goes on
            self._aborted = True
            raise DoorMemoryFailure(KIND_ABORTED, f'{exc}; {TRANSACTION_ABORTED_NOW}') from None
        if isinstance(exc, DoorQueryFailure) and exc.kind == KIND_TIMEOUT:
            # The deadline passed between two statements (none was sent past it): as a statement over its bound
            self._aborted = True
            raise DoorQueryFailure(KIND_ABORTED, f'{_timeout_message()}; {TRANSACTION_ABORTED_NOW}') from None
        if not isinstance(exc, psycopg2.Error) and isinstance(exc, Exception):
            # The door's own refusal, cap or argument: only this operation is undone
            try:
                cur.execute(f'ROLLBACK TO SAVEPOINT {_OP_SAVEPOINT}')
                cur.execute(f'RELEASE SAVEPOINT {_OP_SAVEPOINT}')
            except Exception as caught:  # noqa: BLE001 - a savepoint that cannot be rolled back leaves the transaction unknown
                forget_frames(caught)
                self._aborted = True
            raise exc
        self._aborted = True
        if isinstance(exc, psycopg2.extensions.QueryCanceledError):
            raise DoorQueryFailure(KIND_ABORTED, f'{_timeout_message()}; {TRANSACTION_ABORTED_NOW}') from None
        if isinstance(exc, psycopg2.Error):
            raise DoorQueryFailure(KIND_QUERY, f'{_pg_message(exc)}; {TRANSACTION_ABORTED_NOW}') from None
        raise exc

    def stream(self, cur: Any, statement: str, params: Any, budget: _Budget, shape: _Shape) -> Iterator[Dict[str, Any]]:
        """
        Run a statement, bounded in bytes on the server, and yield its rows as they are fetched.

        The statement is wrapped in ``byte_guard`` over ``shape``'s columns
        (the only ones sent): the server sends at most
        :data:`MAX_RESULT_BYTES` of values, then, from the row that passes
        the cap on, every row with each value NULL and its flag set (with
        ``shape.running`` False, each row is held to the cap alone). No row
        is held back by the cap, so a ``FETCH`` that reaches past the crossing
        row returns at once with a few bytes a row, never scanning the rest
        of the result for rows that would not come. Rows
        ``shape.keep`` leaves out are neither sent nor counted. Each row's
        last column, the guard's flag, is stripped by position; the first
        flagged row is refused as it arrives, and the raise leaves this
        generator through its ``finally``, which closes the cursor at once
        (``CLOSE``: the server stops there), so an over-cap row's data never
        reaches this process and nothing more is fetched. Columns keep their
        names, order and types; the rows keep the statement's order.

        It reads through a server-side (named) cursor: a plain psycopg2
        cursor holds the whole result in libpq's buffer before the first row
        is seen; this one fetches a batch at a time (:meth:`_Budget.batch`:
        round trips, since the server bounds the bytes), and the reader stops
        at the row that passes a cap or ends its page. It runs in the
        operation's transaction, after its ``SET LOCAL``\\ s, and is closed
        before the operation commits (when the iterator is closed or ends).

        Raises:
            DoorQueryFailure: The rows passed the byte cap on the server (``overflow``).
        """
        guarded = byte_guard(
            statement, shape.columns, _guard_suffix(), cap=MAX_RESULT_BYTES, running=shape.running, keep=shape.keep
        )
        named = self.connection().cursor(name=_ROWS_CURSOR)
        # What the operation kept before this read; the read's own kept bytes are its budget's (``[]``: 2 bytes)
        base = self._kept
        try:
            # The DECLARE and each FETCH are statements: each bounded by the operation's time left
            cur.bound()
            named.execute(guarded, params)
            names: Optional[List[str]] = None
            while True:
                wanted = budget.batch()
                # The last batch's rows are consumed: the reservation down to what the operation keeps
                self._settle(base + budget.size - 2)
                cur.bound()
                batch = named.fetchmany(wanted)
                # The gate's flag before a row of the batch is read: NULLed rows are never kept; a pool wait
                # after rows of the operation were kept is a timeout, before any a busy
                gate_check(self._gate, _over_cap, door='vector', moved=self._kept > 0)
                if names is None:
                    # The guard's flag is the last column: not one of the statement's
                    names = [column[0] for column in named.description or ()][:-1]
                for row in batch:
                    *values, over = row
                    # libpq received the row whole, whatever follows: its size decides whether the connection is
                    # kept
                    self.note_received(wire_length(values))
                    if over:
                        raise DoorQueryFailure(
                            KIND_OVERFLOW, f'the result is over the vector door cap of {MAX_RESULT_BYTES} bytes'
                        )
                    budget.saw(values)
                    yield dict(zip(names, values))
                if len(batch) < wanted:
                    return
        finally:
            _close_quietly(named)
            # The read is over (its cursor closed): the reservation down to what the operation keeps
            self._settle(base + budget.size - 2)

    def embedding_value(self, vector: np.ndarray) -> str:
        """The embedding in pgvector's text form, which the ``vector`` column reads."""
        return _pg_vector(vector)

    def lock(self, cur: Any, collection: str) -> None:
        """A transaction-scoped advisory lock on the collection's name."""
        cur.execute(PG_SQL['lock_collection'], (f'rocketride.vector:{collection.lower()}',))

    def create(
        self, cur: Any, collection: str, dims: int, metric: str, m: int, ef_construction: int, keywords: bool
    ) -> None:
        """
        ``_createCollection``: the table, and its HNSW index unless the vectors are too wide.

        The index's operator class follows the metric; the collection name is
        validated and every other part is a fixed word or an int. With
        ``keywords`` the table also gets its keyword column and that
        column's GIN index (``add_keywords``), for :meth:`hybrid`.
        """
        cur.execute(self.format('create_collection', collection, vector_size=int(dims)))
        if keywords:
            cur.execute(self.format('add_keywords', collection))
            cur.execute(self.format('create_keywords_index', collection))
        if dims <= HNSW_MAX_DIMS:
            cur.execute(
                self.format(
                    'create_hnsw_index',
                    collection,
                    index_name=hnsw_index_name(collection),
                    opclass=OPCLASSES[metric],
                    m=int(m),
                    ef_construction=int(ef_construction),
                )
            )

    def recorded_metric(self, cur: Any, collection: str) -> Optional[str]:
        """The metric of the collection's HNSW index's operator class; None without one."""
        cur.execute(PG_SQL['collection_metric'], (pg_relation(collection),))
        row = cur.fetchone()
        if not row:
            return None
        for metric, opclass in OPCLASSES.items():
            if row[0] == opclass:
                return metric
        return None

    def _iterative(self, cur: Any) -> bool:
        """Whether pgvector can continue a filtered HNSW scan (0.8 and later); asked once per connection."""
        if self._iterative_scan is None:
            cur.execute(PG_SQL['pgvector_version'])
            row = cur.fetchone()
            version = row[0] if row else None
            try:
                self._iterative_scan = bool(version) and tuple(int(p) for p in version.split('.')[:2]) >= (0, 8)
            except ValueError:
                self._iterative_scan = False
        return self._iterative_scan

    def search(
        self,
        cur: Any,
        collection: str,
        query: np.ndarray,
        metric: str,
        doc_filter: DocFilter,
        limit: Optional[int],
        retry_below: Optional[float],
        ef_search: Optional[int],
        out: _RowOut,
    ) -> List[Dict[str, Any]]:
        """
        ``PgVectorStoreBase.searchSemantic``, moved.

        A bounded search continues filtered HNSW scans (pgvector 0.8+); an
        unbounded one is exact. When ``retry_below`` is given and a bounded
        search finds fewer than ``limit`` rows scoring at or above it (or, after
        an iterative scan, none), it is confirmed exactly, without the index,
        if the table has an ANN index. Rows with no distance, or scoring under
        ``MIN_SIMILARITY_SCORE``, are left out (``_convertToDocs``). Each hit is
        ``out``'s row with its ``distance`` and ``score``, sized as it arrives.
        """
        where_sql, params = self.where(doc_filter)
        literal = _pg_vector(query)
        operator = METRICS[metric]
        exact = limit is None
        fetch = MAX_ROWS + 1 if exact else limit
        iterative = not exact and self._iterative(cur)
        if iterative:
            cur.execute(PG_SQL['set_iterative_scan'])
        if ef_search is not None:
            cur.execute(PG_SQL['set_ef_search'], (int(ef_search),))

        def hit(record: Dict[str, Any]) -> Optional[Dict[str, Any]]:
            distance = record.pop('distance', None)
            if distance is None or not float(distance) < float('inf'):
                return None
            score = score_of(float(distance), metric)
            if score < MIN_SIMILARITY_SCORE:
                return None
            return dict(out(record), distance=float(distance), score=score)

        # The rows hit() keeps, and only those, are sent and counted against the byte cap on the server
        shape = _Shape(out.columns + ('distance',), keep=_search_keep(metric))

        def run(key: str) -> List[Dict[str, Any]]:
            statement = self.format(key, collection, similarity_operator=operator, where_clause=where_sql)
            # The row cap is counted after minScore, as it was (_capped in the backend)
            return self.rows(cur, statement, (literal, *params, fetch), hit, shape, count_rows=False)

        hits = run('semantic_search_exact' if exact else 'semantic_search')
        if exact or retry_below is None:
            return hits
        usable = sum(found['score'] >= retry_below for found in hits)
        if usable >= limit or (iterative and usable > 0):
            return hits
        cur.execute(PG_SQL['ann_index_exists'], (pg_relation(collection),))
        if not cur.fetchone()[0]:
            return hits
        return run('semantic_search_exact')

    def hybrid(
        self,
        cur: Any,
        collection: str,
        text: str,
        query: np.ndarray,
        metric: str,
        doc_filter: DocFilter,
        limit: int,
        floor: float,
        ef_search: Optional[int],
        out: _RowOut,
        ranking: str = DEFAULT_HYBRID_RANKING,
    ) -> List[Dict[str, Any]]:
        """
        Ranked hybrid search: keyword matches and nearest rows, each list ranked, merged by rank (``hybrid_search``).

        Each list reads its first :data:`HYBRID_DEPTH` x ``limit`` rows, the
        filter applied in both. The meaning list is read as a bounded
        ``search`` reads it (an HNSW scan that continues past filtered rows on
        pgvector 0.8+) and keeps the rows scoring at least ``floor``. Each hit
        is ``out``'s row with its merged ``score``, its ``keywordRank`` and
        ``meaningRank`` (None for a list that does not hold it), and its
        ``meaningScore``: the similarity score a ``search`` gives it (None when
        the meaning list does not hold it), best first. ``ranking`` names the
        merge's constants (:data:`HYBRID_RANKINGS`).
        """
        where_sql, params = self.where(doc_filter)
        and_filter = ('AND ' + where_sql.split('WHERE ', 1)[1]) if where_sql else ''
        depth = min(MAX_ROWS, limit * HYBRID_DEPTH)
        if self._iterative(cur):
            cur.execute(PG_SQL['set_iterative_scan'])
        if ef_search is not None:
            cur.execute(PG_SQL['set_ef_search'], (int(ef_search),))
        statement = self.format(
            'hybrid_search',
            collection,
            similarity_operator=METRICS[metric],
            where_clause=where_sql,
            and_filter=and_filter,
            keep=_search_keep(metric, floor),
            **HYBRID_RANKINGS[ranking],
        )

        def hit(record: Dict[str, Any]) -> Dict[str, Any]:
            ranks = {'keywordRank': record['keyword_rank'], 'meaningRank': record['meaning_rank']}
            distance = record['meaning_distance']
            meaning = None if distance is None else score_of(float(distance), metric)
            return dict(out(record), score=float(record['fused']), meaningScore=meaning, **ranks)

        shape = _Shape(out.columns + ('fused', 'keyword_rank', 'meaning_rank', 'meaning_distance'))
        values = (text, *params, depth, _pg_vector(query), *params, depth, limit)
        return self.rows(cur, statement, values, hit, shape)


class _SqliteStore(_Store):
    """The owner's SQLite file: the same columns, float32 blobs, ranking in numpy (C25)."""

    dialect = 'sqlite'
    sql = SQLITE_SQL
    ph = '?'

    def __init__(self, url: str, slot_key: str = '', op: Optional[Operation] = None, *, probe: bool = False) -> None:
        """
        Keep the URL; connect on the first operation. No operation's deadline is running.

        Args:
            url: The target's URL.
            slot_key: What its transaction slots (C13) are counted by (Target.slot_key: the binding).
            op: The backend's running operation (its deadline and its cancel).
            probe: The on-demand probe's target: the file is opened only if it is there, and
                its journal mode is left as it is.
        """
        super().__init__(url, slot_key, op)
        self._probe = probe
        self._deadline: Optional[float] = None
        self._timed_out = False

    def _progress(self) -> int:
        """
        SQLite's progress handler: interrupt the running statement once the operation's deadline has passed.

        A cancel (Backend.cancel) interrupts it too: ``interrupt`` reaches only
        a statement already running, so a cancel between two is caught here.

        Returns:
            Non-zero to interrupt (SQLite then raises ``interrupted``), 0 to go on.
        """
        deadline = self._deadline
        if deadline is not None and (self._op.cancelled or time.monotonic() > deadline):
            self._timed_out = True
            return 1
        return 0

    def _attach(self, conn: Any) -> None:
        """A cancel reaches SQLite's ``interrupt`` (thread-safe); there is no socket to shut."""
        self._op.attach(conn.interrupt)

    def _connect(self) -> Any:
        """
        Open the file with the OSS pragmas, then confine it to that file; any worker thread may use it, one at a time.

        After the door's own pragmas, :func:`sqlite_guard.guard` denies
        ``ATTACH``, ``DETACH`` and every pragma off its list, and a
        progress handler bounds each operation by
        :data:`MAX_VECTOR_TIMEOUT`.

        ``SQLITE_LIMIT_LENGTH`` is :data:`SQLITE_MAX_LENGTH`: no
        string or BLOB SQLite builds or is bound (``zeroblob``, ``replace``,
        a concatenation, a chunk written) passes what a reply can carry; it
        fails ``string or blob too big``. The driver sets it from Python 3.11
        (``Connection.setlimit``); on an older one the limit stays SQLite's
        default (1,000,000,000 bytes) and only the per-row caps of
        :class:`_Budget` hold.

        A probe's file is opened by :func:`~.backend.sqlite_probe_uri`
        (``mode=rw``), which never creates it, and keeps its journal mode:
        the probe creates and changes nothing.

        Raises:
            DoorConnectFailure: The file cannot be opened.
            DoorTargetMissing: A probe's file is not there.
        """
        from sqlalchemy.engine import make_url  # noqa: PLC0415 - the URL grammar targets.py writes

        try:
            path = make_url(self._url).database or ':memory:'
        except Exception:  # noqa: BLE001 - a URL that does not parse names no file
            raise DoorQueryFailure(KIND_QUERY, 'the vector database URL is not a SQLite URL') from None
        try:
            if self._probe:
                conn = sqlite3.connect(
                    sqlite_probe_uri(path), timeout=5.0, isolation_level=None, check_same_thread=False, uri=True
                )
            else:
                conn = sqlite3.connect(path, timeout=5.0, isolation_level=None, check_same_thread=False)
            for pragma in SQLITE_PRAGMAS:
                if not (self._probe and pragma.startswith('PRAGMA journal_mode')):
                    conn.execute(pragma)
            setlimit = getattr(conn, 'setlimit', None)
            length_limit = getattr(sqlite3, 'SQLITE_LIMIT_LENGTH', None)
            if setlimit is not None and length_limit is not None:
                setlimit(length_limit, SQLITE_MAX_LENGTH)
            # render_page's character count (SQLite's length() stops at a NUL)
            conn.create_function('rr_length', 1, _char_length, deterministic=True)
            # render_page's version digest (Postgres makes it with md5 and string_agg)
            conn.create_aggregate('rr_digest', 3, _RowsDigest)
            sqlite_guard.guard(conn)
            conn.set_progress_handler(self._progress, SQLITE_PROGRESS_STEPS)
        except sqlite3.Error as exc:
            if self._probe and not os.path.exists(path):
                raise DoorTargetMissing() from None
            raise DoorConnectFailure(f'{SQLITE_OPEN_FAILED}: {_sqlite_words(exc)}') from None
        return conn

    def _is_lost(self, exc: BaseException) -> bool:
        """A programming error (a closed database) means the connection is gone."""
        return isinstance(exc, sqlite3.ProgrammingError)

    def _open_outer(self) -> None:
        """``BEGIN IMMEDIATE`` on the connection: the handle's transaction writes, so it takes the write lock now."""
        try:
            self.connection().execute('BEGIN IMMEDIATE')
        except sqlite3.Error as exc:
            raise DoorQueryFailure(KIND_QUERY, _sqlite_words(exc)) from None

    def _commit_outer(self) -> None:
        """``COMMIT`` on the connection."""
        self.connection().execute('COMMIT')

    def _rollback_outer(self) -> None:
        """``ROLLBACK`` on the connection when it is in a transaction; a connection that cannot is dropped."""
        conn = self._conn
        if conn is None:
            return
        try:
            if conn.in_transaction:
                conn.execute('ROLLBACK')
        except Exception as caught:  # noqa: BLE001 - a connection that cannot roll back is dropped
            forget_frames(caught)
            self.drop_connection()

    @contextmanager
    def transaction(self, write: bool) -> Iterator[Any]:
        """
        Yield a cursor inside ``BEGIN IMMEDIATE`` (a write) or ``BEGIN``; commit, or roll back on any failure.

        The operation runs under its deadline, :data:`MAX_VECTOR_TIMEOUT`
        from its start: past it the progress handler interrupts
        the statement and the operation fails as ``timeout``, as a Postgres
        statement over its ``statement_timeout`` does.

        Inside the handle's own transaction the operation runs in a savepoint
        and commits nothing, and SQLite answers as Postgres does: a refusal
        or a cap of the door's own undoes the operation alone; a database
        failure or the deadline aborts the transaction (rolled back at once,
        so it holds no lock; later operations answer ``aborted``, a commit
        ``aborted_commit``); a closed connection ends it (``lost``).
        """
        if self._outer and self._aborted:
            raise DoorQueryFailure(KIND_ABORTED, TRANSACTION_ABORTED)
        outer = self._outer
        conn = self.connection()
        cur = conn.cursor()
        self._timed_out = False
        self._deadline = time.monotonic() + self._op.seconds_left()
        try:
            if outer:
                cur.execute(f'SAVEPOINT {_OP_SAVEPOINT}')
            else:
                cur.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield cur
            cur.execute(f'RELEASE SAVEPOINT {_OP_SAVEPOINT}' if outer else 'COMMIT')
        except BaseException as exc:
            # The rollback must never meet the deadline
            timed_out, self._deadline = self._timed_out, None
            if outer:
                self._fail_in_outer(conn, cur, exc, timed_out)
            try:
                if conn.in_transaction:
                    conn.execute('ROLLBACK')
            except Exception as caught:  # noqa: BLE001 - a connection that cannot roll back is dropped
                forget_frames(caught)
                self.drop_connection()
            if timed_out and isinstance(exc, sqlite3.Error):
                raise DoorQueryFailure(KIND_TIMEOUT, _timeout_message()) from None
            if isinstance(exc, OverflowError):
                raise ValueError(_TOO_LARGE) from None
            if isinstance(exc, sqlite3.Error):
                if isinstance(exc, sqlite3.ProgrammingError):
                    self.drop_connection()
                raise DoorQueryFailure(KIND_QUERY, _sqlite_words(exc)) from None
            raise
        finally:
            self._deadline = None
            _close_quietly(cur)

    def _fail_in_outer(self, conn: Any, cur: Any, exc: BaseException, timed_out: bool) -> None:
        """
        An operation failed inside the handle's own transaction: answer as Postgres would. Always raises.

        Args:
            conn: The connection.
            cur: The operation's cursor.
            exc: What the operation raised.
            timed_out: Whether the progress handler interrupted it.
        """
        if isinstance(exc, sqlite3.ProgrammingError):
            self.drop_connection()
            raise DoorQueryFailure(KIND_LOST, LOST) from None
        if not timed_out and not isinstance(exc, sqlite3.Error) and isinstance(exc, Exception):
            # The door's own refusal, cap or argument (or a number SQLite cannot hold): only this operation is undone
            try:
                cur.execute(f'ROLLBACK TO SAVEPOINT {_OP_SAVEPOINT}')
                cur.execute(f'RELEASE SAVEPOINT {_OP_SAVEPOINT}')
            except Exception as caught:  # noqa: BLE001 - a savepoint that cannot be rolled back leaves the transaction unknown
                forget_frames(caught)
                self._abort_outer(conn)
            if isinstance(exc, OverflowError):
                raise ValueError(_TOO_LARGE) from None
            raise exc
        # A database failure or the deadline: the transaction is aborted, as Postgres leaves it, and rolled back now
        # (an interrupt may already have rolled it back)
        self._abort_outer(conn)
        if timed_out:
            raise DoorQueryFailure(KIND_ABORTED, f'{_timeout_message()}; {TRANSACTION_ABORTED_NOW}') from None
        if isinstance(exc, sqlite3.Error):
            raise DoorQueryFailure(KIND_QUERY, f'{_sqlite_words(exc)}; {TRANSACTION_ABORTED_NOW}') from None
        raise exc

    def _abort_outer(self, conn: Any) -> None:
        """Mark the handle's transaction aborted and roll its work back now; the slot stays taken until it ends."""
        self._aborted = True
        try:
            if conn.in_transaction:
                conn.execute('ROLLBACK')
        except Exception as caught:  # noqa: BLE001 - a connection that cannot roll back is dropped (and the transaction ends)
            forget_frames(caught)
            self.drop_connection()

    def any_of(self, column: str) -> str:
        """``column`` is one of a bound JSON array."""
        return f'{column} IN (SELECT value FROM json_each(?))'

    def array(self, values: Sequence[Any]) -> str:
        """A list as one JSON array."""
        return json.dumps(list(values))

    def embedding_value(self, vector: np.ndarray) -> bytes:
        """A little-endian float32 blob."""
        return np.asarray(vector, dtype='<f4').tobytes()

    def offset_limit(self, params: list, offset: int, limit: int) -> list:
        """SQLite writes every page ``LIMIT ... OFFSET``."""
        return params + [limit, offset]

    def paths_where(self, parent: Optional[str]) -> Tuple[str, list]:
        """``getPaths``'s filter, with SQLite's false."""
        where_sql, params = super().paths_where(parent)
        return where_sql.replace('isDeleted = FALSE', 'isDeleted = 0', 1), params

    def create(
        self, cur: Any, collection: str, dims: int, metric: str, m: int, ef_construction: int, keywords: bool
    ) -> None:
        """
        The table, and the collection's metric in the metadata table (SQLite has no index to hold it).

        Raises:
            DoorRefusal: ``keywords`` was asked: SQLite keeps no keyword index.
        """
        if keywords:
            raise DoorRefusal(KEYWORDS_NEED_POSTGRES)
        cur.execute(self.format('create_collection', collection))
        cur.execute(SQLITE_SQL['create_meta'])
        cur.execute(SQLITE_SQL['set_metric'], (collection.lower(), metric))

    def recorded_metric(self, cur: Any, collection: str) -> Optional[str]:
        """The metric the metadata table records; None when it records none."""
        cur.execute(SQLITE_SQL['meta_exists'])
        if not cur.fetchone()[0]:
            return None
        cur.execute(SQLITE_SQL['collection_metric'], (collection.lower(),))
        row = cur.fetchone()
        return row[0] if row and row[0] in METRICS else None

    def drop(self, cur: Any, collection: str) -> None:
        """Drop the table and forget its metric."""
        super().drop(cur, collection)
        cur.execute(SQLITE_SQL['meta_exists'])
        if cur.fetchone()[0]:
            cur.execute(SQLITE_SQL['forget_metric'], (collection.lower(),))

    def search(
        self,
        cur: Any,
        collection: str,
        query: np.ndarray,
        metric: str,
        doc_filter: DocFilter,
        limit: Optional[int],
        retry_below: Optional[float],
        ef_search: Optional[int],
        out: _RowOut,
    ) -> List[Dict[str, Any]]:
        """
        Rank the filtered rows in numpy, exactly, as pgvector's exact search would.

        Refuses a collection above :data:`SQLITE_MAX_CHUNKS`. Reads the
        embeddings :data:`_SQLITE_BATCH` rows at a time, keeps one distance per
        row, and reads the rest of only the rows it returns. A row whose
        distance is undefined (NaN: a zero vector under cosine) is left out.
        Every SQLite search is exact, so ``retry_below`` and ``ef_search`` change nothing.
        """
        total = self.count(cur, collection)
        if total > SQLITE_MAX_CHUNKS:
            raise DoorRefusal(
                f'the collection {collection} holds {total} chunks; a SQLite vector store searches at most '
                f'{SQLITE_MAX_CHUNKS}. Set RR_DB_BROKER_URL and RR_DB_BROKER_TOKEN to use Postgres with pgvector'
            )
        dims = len(query)
        # A read: any number of setup records, the first one's size checked when there is one
        have_dims, _, _ = self.setup(cur, collection)
        if have_dims and have_dims != dims:
            raise DoorQueryFailure(KIND_QUERY, f'different vector dimensions {have_dims} and {dims}')

        where_sql, params = self.where(doc_filter)
        width = dims * 4
        # Only a blob of the collection's width comes back (any other is NULL, its bytes never read), so a batch
        # of rows holds at most its rows times that width: bounded in bytes by SQLITE_MAX_LENGTH
        cur.execute(self.format('search_embeddings', collection, where_clause=where_sql), [width] + params)
        batch_rows = max(1, min(_SQLITE_BATCH, SQLITE_MAX_LENGTH // (width + 16)))
        ids: List[np.ndarray] = []
        found: List[np.ndarray] = []
        while True:
            batch = cur.fetchmany(batch_rows)
            if not batch:
                break
            good = [
                (row_id, blob) for row_id, blob in batch if isinstance(blob, (bytes, memoryview)) and len(blob) == width
            ]
            if not good:
                continue
            matrix = np.frombuffer(b''.join(bytes(blob) for _, blob in good), dtype='<f4').reshape(len(good), dims)
            ids.append(np.fromiter((row_id for row_id, _ in good), dtype=np.int64, count=len(good)))
            found.append(distances(matrix, query, metric))
        if not ids:
            return []
        all_ids = np.concatenate(ids)
        all_distances = np.concatenate(found)
        finite = np.isfinite(all_distances)
        all_ids, all_distances = all_ids[finite], all_distances[finite]
        order = np.lexsort((all_ids, all_distances))
        take = order[: (MAX_ROWS + 1 if limit is None else limit)]

        ranked: List[Tuple[int, float, float]] = []
        for index in take:
            distance = float(all_distances[index])
            score = score_of(distance, metric)
            if score >= MIN_SIMILARITY_SCORE:
                ranked.append((int(all_ids[index]), distance, score))
        if not ranked:
            return []
        rows = self.rows(
            cur,
            self.format('rows_by_id', collection),
            (json.dumps([row_id for row_id, _, _ in ranked]),),
            out,
            _Shape(out.columns),
            count_rows=False,
        )
        by_id = {row['id']: row for row in rows}
        return [
            dict(by_id[row_id], distance=distance, score=score) for row_id, distance, score in ranked if row_id in by_id
        ]


# ==== The setup cache ========================================================

#: A collection's setup facts: the first setup record's vector size and model, how many setup records there are,
#: and the metric the collection records (None when it records none).
SetupFacts = Tuple[int, str, int, Optional[str]]


class _SetupCache:
    """
    Setup facts keyed by (target key, collection), each served to a read for a bounded time.

    ``info`` without ``count`` read the setup record every call (``COUNT(*)
    OVER ()`` with ``WHERE objectId = 'schema'``: a sequential scan, as no
    index covers objectId), where the node's existence check was one
    ``pg_tables`` lookup. A read now takes the facts from here; a miss reads
    them once, as before. Writes never take them from here (see
    :meth:`VectorBackend._control`).

    Thread-safe: every handle's worker reads and writes it. An entry is
    dropped when this process ensures or drops the collection (no document
    write can touch its setup record); another server process's
    change to them is seen once the entry is :data:`SETUP_TTL` seconds old.
    """

    def __init__(self, ttl: float, limit: int, clock: Callable[[], float] = time.monotonic) -> None:
        """
        Build an empty cache.

        Args:
            ttl: Seconds an entry is served.
            limit: Entries kept at most.
            clock: The monotonic clock the ages are read from.
        """
        self.ttl = ttl
        self.limit = limit
        self.clock = clock
        self._entries: 'OrderedDict[Tuple[str, str], Tuple[float, SetupFacts]]' = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: Tuple[str, str]) -> Optional[SetupFacts]:
        """Return the live entry for ``key``, or None (an expired entry is dropped)."""
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            stored, facts = entry
            if self.clock() - stored >= self.ttl:
                del self._entries[key]
                return None
            self._entries.move_to_end(key)
            return facts

    def put(self, key: Tuple[str, str], facts: SetupFacts) -> None:
        """Keep ``facts`` for ``key``, dropping the least recently used entry past the limit."""
        with self._lock:
            self._entries[key] = (self.clock(), facts)
            self._entries.move_to_end(key)
            while len(self._entries) > self.limit:
                self._entries.popitem(last=False)

    def drop(self, key: Tuple[str, str]) -> None:
        """Forget ``key``; nothing happens when it is not held."""
        with self._lock:
            self._entries.pop(key, None)

    def clear(self) -> None:
        """Forget every entry."""
        with self._lock:
            self._entries.clear()


#: The one setup cache of the server process.
SETUPS = _SetupCache(SETUP_TTL, SETUP_CACHE_LIMIT)


# ==== The backend ============================================================


class VectorBackend:
    """
    One handle's vector door to one target (``Backend``, :mod:`.backend`).

    Operations, as ``gw.vec.<op>`` names them, and their wire shapes. A chunk
    sent is ``{objectId, chunkId, content, embedding, parent, nodeId,
    permissionId, isTable, tableId}``, optionally ``isDeleted``, ``vectorSize``
    and ``modelName``. A row returned is the whole stored row: those nine and
    ``id``, ``isDeleted``, ``vectorSize`` and ``modelName``, as stored; its
    ``embedding`` only when the call asks with ``withEmbeddings: true``. A
    ``filter`` is ``DocFilter.model_dump(mode='json')``; an operation's own
    ``limit``/``offset`` argument wins over the filter's, and a None limit is
    unbounded (up to the caps).

    ===========  ====================================================  =============================================
    Op           Arguments                                             Reply body
    ===========  ====================================================  =============================================
    ensure       collection, dims, metric='cosine', model='',          {created, dims, metric, model}
                 index={m, efConstruction}, keywords=False
    info         collection, count=False                               {exists, dims, model, metric, setupRows,
                                                                       count (only when asked)}
    upsert       collection, chunks, model?                            {written}
    search       collection, embedding, limit=10, filter, minScore,    {rows: [row + distance + score]}
                 exactRetryBelow, efSearch, metric,
                 withEmbeddings=False
    hybrid       collection, text, embedding, limit=10, filter,        {rows: [row + score + keywordRank +
                 minScore, efSearch, metric, withEmbeddings=False,      meaningRank]}
                 ranking='standard'
    keyword      collection, text, limit=10, offset=0, filter,         {rows: [row]}
                 withEmbeddings=False
    get          collection, filter, limit=100, offset=0,              {rows: [row]}
                 withEmbeddings=False
    delete       collection, objectIds                                 {deleted}
    set_deleted  collection, objectIds, deleted                        {updated}
    list         collection, parent, deleted=False, offset=0,          {items: [{objectId, parent, chunks}], total}
                 limit=100
    paths        collection, parent, offset=0, limit=1000              {paths: {parent: objectId}}
    render       collection, objectId, offset=0, length=None,          {text, offset, total, next, version}
                 version?
    drop         collection                                            {}
    begin        -                                                     {inTransaction: true}
    commit       -                                                     {inTransaction: false}
    rollback     -                                                     {inTransaction: false}
    ===========  ====================================================  =============================================

    A ``render`` page answers the object's ``version``, an opaque string
    (``"<count>.<digest>"``, its row count and a digest of its rows' ids
    and content); a page asked with a ``version`` that is no longer the
    object's is refused with the kind ``document_changed`` and no text
    (:class:`DocumentChanged`), so a reader of many pages never joins two
    versions of one object.

    Between ``begin`` and ``commit``/``rollback`` every operation runs inside
    the handle's one transaction (each in a savepoint of it) instead of a
    transaction of its own; the kinds are the database door's
    (``aborted``, ``aborted_commit``, ``no_transaction``, ``lost``,
    ``not_committed``).
    """

    def __init__(self, target: Target) -> None:
        """
        Bind the handle to its target; the connection opens on the first operation.

        Raises:
            DoorRefusal: The target's dialect is not one this door serves.
        """
        # The running operation: its deadline, and its cancel from another thread (Backend.cancel)
        self._op = _operation()
        if target.dialect == 'postgresql':
            self._store: _Store = _PgStore(
                target.url,
                target.slot_key,
                self._op,
                party=target.org_id,
                person=target.person,
                owner=target.owner,
            )
        elif target.dialect == 'sqlite':
            self._store = _SqliteStore(target.url, target.slot_key, self._op, probe=target.probe)
        else:
            raise DoorRefusal(f'the vector door does not serve a {target.dialect!r} database')
        self.dialect = target.dialect
        # The key of the target's entries in SETUPS
        self._key = target.key
        # The setup record a write read inside the handle's own transaction, by collection (lower case): its
        # later slices reuse it; emptied when a transaction begins or ends
        self._txn_control: Dict[str, Tuple[int, str]] = {}
        self._lock = threading.Lock()
        self._closed = False
        # The metric each collection was last ensured with on this handle: what a
        # search scores by when it names none and the collection records none (a
        # Postgres collection wider than HNSW_MAX_DIMS has no index to record it).
        self._ensured_metric: Dict[str, str] = {}
        self._ops: Dict[str, Callable[[Dict[str, Any]], Dict[str, Any]]] = {
            'ensure': self._ensure,
            'info': self._info,
            'upsert': self._upsert,
            'search': self._search,
            'hybrid': self._hybrid,
            'keyword': self._keyword,
            'get': self._get,
            'delete': self._delete,
            'set_deleted': self._set_deleted,
            'list': self._list,
            'paths': self._paths,
            'render': self._render,
            'drop': self._drop,
            'begin': self._begin,
            'commit': self._commit,
            'rollback': self._rollback,
        }

    @property
    def in_transaction(self) -> bool:
        """Whether the handle's own transaction (``begin``) is open; outside one every operation is its own."""
        return self._store.in_transaction

    def call(self, op: str, args: Dict[str, Any], data: Optional[bytes]) -> Tuple[Dict[str, Any], Optional[bytes]]:
        """
        Run one operation (see the class's table).

        The operation has one deadline, :data:`MAX_VECTOR_TIMEOUT` from
        now, across every statement, FETCH and COMMIT it sends (each bounded
        by the time left), and :meth:`cancel` stops it from another thread.

        Raises:
            DoorRefusal: A refusal for the user (an unknown operation, a closed handle, a limit, a mismatch).
            DoorQueryFailure: The database's failure, or an overflow; ``timeout`` past the deadline or after
                :meth:`cancel`.
            DoorMemoryFailure: ``not_committed``: inside the handle's transaction, a large row's buffer the pool
                could not count dropped the connection, which ended the transaction.
            ValueError: Arguments not of the operation's shape.
        """
        handler = self._ops.get(op)
        if handler is None:
            raise DoorRefusal(f'the vector door has no operation {op!r}')
        if not isinstance(args, dict):
            raise ValueError('the arguments must be an object')
        try:
            with self._lock:
                if self._closed:
                    raise DoorRefusal('this vector handle is closed')
                self._op.start(MAX_VECTOR_TIMEOUT)
                self._store.begin_op()
                self._store.start_rows()
                outer = self._store.in_transaction
                # Whether the connection is dropped at this operation's end: it received a row past
                # DROP_CONNECTION_AFTER_ROW_BYTES that the pool could not keep counted inside the transaction
                drop_now = False
                failure: Optional[BaseException] = None
                body: Dict[str, Any] = {}
                charge: Optional[Charge] = None
                try:
                    body = handler(args)
                    size = _bounded_size(body)
                    # The reply's bytes stay counted until its frame is written, at what framing it costs;
                    # a reply of a page or more waits for the rest of its charge first
                    charge = self._store.hand_reply(int(CHARGE_VECTOR * size), size >= _TOP_UP_BYTES)
                except BaseException as exc:
                    failure = exc
                    # Inside the handle's transaction a failed operation is rolled back to its savepoint, and with it
                    # go the locks it took (its read of a setup record's among them): another process may now drop
                    # and recreate the collection, so the next slice reads the setup record again
                    self._txn_control.clear()
                if self._store.in_transaction and self._store.received_large():
                    # Inside the handle's transaction the connection cannot go, answered or refused: its grown buffer
                    # stays counted until the transaction ends; a pool that cannot count it ends the
                    # transaction, the connection dropped below, and an answer that had none is refused for it
                    try:
                        self._store.keep_retained()
                    except PoolWaitFailure as exc:
                        drop_now = True
                        if failure is None:
                            failure = exc
                # The operation's rows are in its reply or refused: its reservation in the byte pool goes back; the
                # limit that held a wait of it is read before a cancel drops its connection (memory rule 3)
                self._store.end_op()
                waited = self._store.pool_wait_limit()
                cancelled = self._op.end()
                # Whether a transaction of the handle's is still open, and so ends with a cancelled connection
                still_open = self._store.in_transaction
                if cancelled:
                    # A cancelled operation's connection is never used again (Backend.cancel); the handle's own
                    # transaction ends with it, and its slot is given back
                    self._store.drop_connection()
                    self._txn_control.clear()
                if self._closed:
                    self._store.drop_connection()
                elif drop_now or (not self._store.in_transaction and self._store.received_large()):
                    # The connection received a row past DROP_CONNECTION_AFTER_ROW_BYTES, answered or refused, and no
                    # transaction of the handle's holds it (or this one could not be kept counted): libpq's input buffer
                    # kept that row's size, so the connection goes and the next operation reconnects
                    self._store.drop_connection()
                    if drop_now:
                        # The transaction ended with the connection: what it learned of its collections goes too
                        self._txn_control.clear()
                # A cancelled operation answers timeout when it failed, and when it succeeded inside a transaction
                # the cancel then ended (its work went with it); one that finished its own unit, a commit or a
                # rollback stands
                if cancelled and (isinstance(failure, Exception) or (failure is None and still_open)):
                    # timeout
                    stopped = self._op.timeout()
                    words = str(stopped)
                    if outer or still_open:
                        words = f'{words}; {CANCELLED_IN_TRANSACTION}'
                    if charge is not None:
                        charge.release()
                    raise _waited_failure(DoorQueryFailure(stopped.kind, words), waited) from None
                if drop_now and isinstance(failure, Exception):
                    # The transaction ended with the dropped connection and nothing of it was committed: answered
                    # not_committed, which ends the node's record of it (a timeout would have it ask again inside a
                    # transaction that is gone, and commit what follows as units of their own)
                    if charge is not None:
                        charge.release()
                    words = str(failure)
                    if CANCELLED_IN_TRANSACTION not in words:
                        words = f'{words}; {CANCELLED_IN_TRANSACTION}'
                    raise DoorMemoryFailure(KIND_NOT_COMMITTED, words) from None
                if failure is not None:
                    if charge is not None:
                        charge.release()
                    told = _waited_failure(failure, waited)
                    if told is failure:
                        raise failure
                    raise told from None
                return (Reply.of(body, charge) if charge is not None else body), None
        finally:
            # A close that came after the last closed check above found the lock held and closed nothing: the
            # operation closes the connection now, once the lock is free (close sets the flag before it tries the
            # lock, so one of the two always closes it)
            if self._closed and self._lock.acquire(blocking=False):
                try:
                    self._store.drop_connection()
                except Exception as caught:  # noqa: BLE001 - the operation's own answer or failure stands
                    forget_frames(caught)
                finally:
                    self._lock.release()

    def cancel(self) -> None:
        """
        Stop the running operation from another thread (``Backend.cancel``); idempotent, never raises.

        Postgres: psycopg2's ``cancel``, then, when the operation has not
        ended within ``CANCEL_GRACE`` seconds, the socket shut so the blocked
        call returns. SQLite: ``interrupt`` (and the progress handler, for a
        statement not yet running). The operation answers ``timeout``, and its
        connection is closed, the handle's own transaction with it: the next
        operation opens a new one. Nothing happens when no operation runs.
        """
        self._op.cancel()

    def close(self) -> None:
        """
        Close the connection; idempotent, never raises.

        Closing rolls back the handle's own transaction, if one is open, and
        gives its slot back. While an operation runs, the operation closes it
        as it finishes.
        """
        self._closed = True
        if self._lock.acquire(blocking=False):
            try:
                self._store.drop_connection()
            except Exception as caught:  # noqa: BLE001 - close never raises
                forget_frames(caught)
                pass
            finally:
                self._lock.release()

    # ---- setup facts --------------------------------------------------------

    def _forget_setup(self, collection: str) -> None:
        """This process changed the collection's setup (ensure, drop): forget it."""
        SETUPS.drop((self._key, collection.lower()))
        self._txn_control.pop(collection.lower(), None)

    def _setup_facts(self, cur: Any, collection: str) -> SetupFacts:
        """
        A read's setup facts: from :data:`SETUPS` while fresh, else read once (the setup record and the metric).

        Facts read inside the handle's own transaction are not kept: they
        may be the transaction's own, uncommitted.
        """
        key = (self._key, collection.lower())
        facts = SETUPS.get(key)
        if facts is None:
            dims, model, setup_rows = self._store.setup(cur, collection)
            facts = (dims, model, setup_rows, self._store.recorded_metric(cur, collection))
            if not self._store.in_transaction:
                SETUPS.put(key, facts)
        return facts

    def _control(self, cur: Any, collection: str) -> Tuple[int, str]:
        """
        A write's setup record (exactly one, ``_checkCollectionExists``'s rule): never from :data:`SETUPS`.

        Two server processes on one database see each other's changes to the
        cache only after :data:`SETUP_TTL`, so a write decides from the
        database: outside the handle's own transaction every write reads the
        setup record itself, as the node checked on every call. Inside it the
        first write reads it and the transaction's later slices reuse that:
        from its first write the transaction holds the table's lock, so no
        other process can drop or recreate the collection under it, and an
        ensure or a drop in this process forgets it.

        Raises:
            DoorRefusal: There is not exactly one setup record.
        """
        if not self._store.in_transaction:
            return self._store.control(cur, collection)
        key = collection.lower()
        facts = self._txn_control.get(key)
        if facts is None:
            facts = self._store.control(cur, collection)
            self._txn_control[key] = facts
        return facts

    # ---- operations -------------------------------------------------------

    def _metric_for(self, cur: Any, collection: str, requested: Optional[str]) -> str:
        """
        The metric a search scores by.

        The ``metric`` argument first (``rocketride_vector``'s ``similarity``
        picked the operator at each search); then the collection's own record
        (the HNSW index's operator class, or SQLite's metadata table); then the
        one this handle last ensured the collection with; cosine last.
        """
        if requested is not None:
            return requested
        return self._store.recorded_metric(cur, collection) or self._ensured_metric.get(collection.lower()) or 'cosine'

    def _ensure(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create the collection when absent; refuse an existing one whose dims or model differ.

        A new collection whose name the SQLite guard will not read is refused,
        on both dialects (:func:`_refuse_pragma_name`); an existing one (a
        Postgres collection a node made before the door) is ensured as before.
        ``keywords`` makes a new collection with a keyword index (for
        ``hybrid``; PostgreSQL only), and refuses an existing one without it,
        as other dims are refused: the table is never rebuilt.
        """
        collection = _collection(args)
        dims = _int(args, 'dims', None, 1, MAX_DIMS)
        if dims is None:
            raise ValueError('dims is required')
        metric = _metric(args.get('metric') or 'cosine')
        model = _optional_str(args, 'model') or ''
        keywords = _bool(args, 'keywords', False)
        index = args.get('index') or {}
        if not isinstance(index, dict):
            raise ValueError('index must be an object {m, efConstruction}')
        m = _int(index, 'm', DEFAULT_HNSW_M, *HNSW_M_RANGE)
        ef_key = 'efConstruction' if index.get('efConstruction') is not None else 'ef_construction'
        ef_construction = _int(index, ef_key, DEFAULT_HNSW_EF_CONSTRUCTION, *HNSW_EF_CONSTRUCTION_RANGE)
        # pgvector needs ef_construction >= 2 * m, or CREATE INDEX fails (rocketride_vector's rule).
        ef_construction = max(ef_construction, 2 * m)

        store = self._store
        try:
            with store.transaction(write=True) as cur:
                store.lock(cur, collection)
                if store.exists(cur, collection):
                    have_dims, have_model = store.control(cur, collection)
                    if have_dims != dims:
                        raise DoorRefusal(
                            f'the collection {collection} holds vectors of {have_dims} dimensions, not {dims}'
                        )
                    if have_model != model:
                        raise DoorRefusal(
                            f'the collection {collection} was embedded with {have_model!r}, not {model!r}'
                        )
                    if keywords and not store.has_keywords(cur, collection):
                        raise DoorRefusal(_no_keywords(collection))
                    have_metric = store.recorded_metric(cur, collection) or self._ensured_metric.get(
                        collection.lower(), metric
                    )
                    self._ensured_metric[collection.lower()] = have_metric
                    return {'created': False, 'dims': have_dims, 'metric': have_metric, 'model': have_model}
                _refuse_pragma_name(collection)
                store.create(cur, collection, dims, metric, m, ef_construction, keywords)
                store.insert(cur, collection, [_control_row(dims, model)])
        finally:
            self._forget_setup(collection)
        self._ensured_metric[collection.lower()] = metric
        return {'created': True, 'dims': dims, 'metric': metric, 'model': model}

    def _info(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Whether the collection exists, its dims, model and metric, its setup records, and on request its row count.

        Without ``count`` (the default) the database is asked one thing, the
        ``pg_tables`` lookup (SQLite: ``sqlite_master``) that was
        ``rocketride_vector``'s existence check, and the rest comes from
        :data:`SETUPS` while fresh (:data:`SETUP_TTL`). On a miss the setup
        record (``setup_record``: the first one's dims and model, and how many
        there are) and the recorded metric (the HNSW index's operator class,
        SQLite: the metadata table) are read once; the reply has no ``count``.
        ``count: true`` adds ``COUNT(*)`` of the table. A read
        never refuses a collection for having no setup record or several.
        A change by another server process shows within
        :data:`SETUP_TTL` seconds; this process's own ensure or drop shows at once.
        """
        collection = _collection(args)
        with_count = _bool(args, 'count', False)
        store = self._store
        with store.transaction(write=False) as cur:
            if not store.exists(cur, collection):
                SETUPS.drop((self._key, collection.lower()))
                body: Dict[str, Any] = {'exists': False, 'dims': 0, 'model': '', 'metric': None, 'setupRows': 0}
                if with_count:
                    body['count'] = 0
                return body
            if with_count:
                # A table that is not shaped like a collection is not counted, in words
                store.check_shape(cur, collection, 'count')
            dims, model, setup_rows, recorded = self._setup_facts(cur, collection)
            metric = recorded or self._ensured_metric.get(collection.lower())
            body = {'exists': True, 'dims': dims, 'model': model, 'metric': metric, 'setupRows': setup_rows}
            if with_count:
                body['count'] = store.count(cur, collection)
            return body

    def _upsert(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Write chunks in one unit; only an object whose chunk 0 is in the batch is replaced (``addChunks``)."""
        collection = _collection(args)
        chunks = args.get('chunks')
        if not isinstance(chunks, list):
            raise ValueError('chunks must be a list')
        if len(chunks) > MAX_UPSERT_CHUNKS:
            raise ValueError(f'chunks holds {len(chunks)}; one upsert takes at most {MAX_UPSERT_CHUNKS}')
        model = _optional_str(args, 'model')
        if not chunks:
            return {'written': 0}
        store = self._store
        with store.transaction(write=True) as cur:
            if not store.exists(cur, collection):
                raise DoorRefusal(f'the collection {collection} does not exist; ensure it first')
            # Read here every call, or once per handle transaction (_control): never from SETUPS
            dims, have_model = self._control(cur, collection)
            if model is not None and model != have_model:
                raise DoorRefusal(f'The collection uses {have_model} but the document was encoded with {model}')
            # Every chunk is checked before anything is written; none is the setup record (_chunk_row)
            rows = [_chunk_row(chunk, index, dims, have_model) for index, chunk in enumerate(chunks)]
            replace = _object_ids_to_replace(rows)
            if replace:
                store.delete_objects(cur, collection, replace)
            store.insert(cur, collection, rows)
        return {'written': len(rows)}

    def _search(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """The rows nearest an embedding, nearest first, each with its distance and score."""
        collection = _collection(args)
        query = decode_embedding(args.get('embedding'))
        limit = _limit(args, DEFAULT_SEARCH_LIMIT, unbounded=True)
        doc_filter = _filter(args)
        min_score = _number(args, 'minScore')
        retry_below = _number(args, 'exactRetryBelow')
        ef_search = _int(args, 'efSearch', None, *EF_SEARCH_RANGE)
        requested = None if args.get('metric') is None else _metric(args['metric'])
        out = _out(args)
        store = self._store
        with store.transaction(write=False) as cur:
            if not store.exists(cur, collection):
                return {'rows': []}
            metric = self._metric_for(cur, collection, requested)
            hits = store.search(cur, collection, query, metric, doc_filter, limit, retry_below, ef_search, out)
        rows = [row for row in hits if min_score is None or row['score'] >= min_score]
        return {'rows': _capped(rows)}

    def _hybrid(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Ranked hybrid search: the rows holding ``text``'s words and the rows nearest ``embedding``, merged by rank.

        Each row is a ``search`` row whose ``score`` is its merged score
        (``ranking``, one of :data:`HYBRID_RANKINGS`, default ``standard``), with
        its rank in each list and its similarity score in the meaning list
        (``meaningScore``, None outside it). ``minScore`` is the meaning list's
        lowest similarity score, never under the 0.20 floor; a keyword match
        needs no score. The filter applies to both lists. A collection made
        without ``keywords`` is refused.
        """
        collection = _collection(args)
        text = args.get('text')
        if not isinstance(text, str):
            raise ValueError('text must be a string')
        query = decode_embedding(args.get('embedding'))
        limit = _limit(args, DEFAULT_SEARCH_LIMIT, unbounded=False)
        doc_filter = _filter(args)
        min_score = _number(args, 'minScore')
        floor = MIN_SIMILARITY_SCORE if min_score is None else max(MIN_SIMILARITY_SCORE, min_score)
        ef_search = _int(args, 'efSearch', None, *EF_SEARCH_RANGE)
        requested = None if args.get('metric') is None else _metric(args['metric'])
        ranking = DEFAULT_HYBRID_RANKING if args.get('ranking') is None else args['ranking']
        if not isinstance(ranking, str) or ranking not in HYBRID_RANKINGS:
            raise ValueError(f'ranking must be one of {", ".join(HYBRID_RANKINGS)}')
        out = _out(args)
        store = self._store
        with store.transaction(write=False) as cur:
            if not store.exists(cur, collection):
                return {'rows': []}
            if not store.has_keywords(cur, collection):
                raise DoorRefusal(_no_keywords(collection))
            metric = self._metric_for(cur, collection, requested)
            rows = store.hybrid(cur, collection, text, query, metric, doc_filter, limit, floor, ef_search, out, ranking)
        return {'rows': rows}

    def _keyword(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        The rows whose content holds ``text`` (SQL LIKE, case-sensitive), one page.

        Ordered by objectId, chunkId and id (a keyword match has no rank), so
        ``offset`` pages a match larger than the caps; the filter's offset
        applies when the argument is absent, as for ``get``.
        """
        collection = _collection(args)
        text = args.get('text')
        if not isinstance(text, str):
            raise ValueError('text must be a string')
        limit = _limit(args, DEFAULT_SEARCH_LIMIT, unbounded=True)
        offset = _offset(args)
        doc_filter = _filter(args)
        out = _out(args)
        store = self._store
        with store.transaction(write=False) as cur:
            if not store.exists(cur, collection):
                return {'rows': []}
            rows = store.keyword(
                cur, collection, text, doc_filter, MAX_ROWS + 1 if limit is None else limit, offset, out
            )
        return {'rows': rows}

    def _get(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """The rows matching a filter, by objectId, chunkId and id."""
        collection = _collection(args)
        doc_filter = _filter(args)
        limit = _limit(args, DEFAULT_GET_LIMIT, unbounded=True)
        offset = _offset(args)
        out = _out(args)
        store = self._store
        with store.transaction(write=False) as cur:
            if not store.exists(cur, collection):
                return {'rows': []}
            rows = store.get(cur, collection, doc_filter, MAX_ROWS + 1 if limit is None else limit, offset, out)
        return {'rows': rows}

    def _delete(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Delete every chunk of the objects named."""
        collection = _collection(args)
        object_ids = _object_ids(args)
        if not object_ids:
            return {'deleted': 0}
        store = self._store
        with store.transaction(write=True) as cur:
            if not store.exists(cur, collection):
                return {'deleted': 0}
            return {'deleted': store.delete_objects(cur, collection, object_ids)}

    def _set_deleted(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Mark the objects named deleted (True) or active (False); the chunk rows matched."""
        collection = _collection(args)
        object_ids = _object_ids(args)
        deleted = args.get('deleted')
        if not isinstance(deleted, bool):
            raise ValueError('deleted must be true or false')
        if not object_ids:
            return {'updated': 0}
        store = self._store
        with store.transaction(write=True) as cur:
            if not store.exists(cur, collection):
                return {'updated': 0}
            return {'updated': store.mark(cur, collection, object_ids, deleted)}

    def _list(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """One item per object, by objectId, in one state; and how many there are."""
        collection = _collection(args)
        parent = _optional_str(args, 'parent')
        deleted = _bool(args, 'deleted', False)
        offset = _int(args, 'offset', 0, 0)
        limit = _limit(args, DEFAULT_LIST_LIMIT, unbounded=False)
        store = self._store
        with store.transaction(write=False) as cur:
            if not store.exists(cur, collection):
                return {'items': [], 'total': 0}
            items, total = store.list(cur, collection, parent, deleted, offset, limit)
        return {'items': items, 'total': total}

    def _paths(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """One objectId per distinct parent path, keyed by the path (a NULL parent as ``''``)."""
        collection = _collection(args)
        parent = _optional_str(args, 'parent')
        offset = _int(args, 'offset', 0, 0)
        limit = _limit(args, DEFAULT_PATHS_LIMIT, unbounded=False)
        store = self._store
        with store.transaction(write=False) as cur:
            if not store.exists(cur, collection):
                return {'paths': {}}
            rows = store.paths(cur, collection, parent, offset, limit)
        return {'paths': {('' if path is None else path): object_id for path, object_id in rows}}

    def _render(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        One page of the object's content: ``{text, offset, total, next, version}``.

        The text is ``render``'s (its chunks joined in chunkId order), and only
        the page of it is built, from the chunks the page covers, read as they
        arrive (:meth:`_Store.render`). ``offset`` and ``length`` count characters
        (Unicode code points), not bytes, and so does ``total``: both ends hold
        the text as a str and JSON carries code points, so a page can never
        split a character, where a byte offset could land inside a multi-byte
        UTF-8 sequence. ``length`` None, or past :data:`RENDER_PAGE_CHARS`, is
        :data:`RENDER_PAGE_CHARS`. ``next`` is the next page's offset, None on
        the last page; an offset at or past the end gives ``''`` and None.
        Each page is one statement, so its text, ``total`` and ``version``
        are of one snapshot.

        ``version`` is the object's (:meth:`_Store.render`). A request that
        carries one, as every page after a reader's first does, is answered
        only while it is still the object's: otherwise the page is refused
        (:class:`DocumentChanged`) and its text is not sent, so pages of two
        versions are never joined. A request with none is answered as it
        always was. Nothing is held between pages.

        Raises:
            DocumentChanged: The object's version is no longer ``version``.
            ValueError: A ``version`` not of a page's form (:data:`RENDER_VERSION`).
        """
        collection = _collection(args)
        object_id = args.get('objectId')
        if not isinstance(object_id, str):
            raise ValueError('objectId must be a string')
        offset = _int(args, 'offset', 0, 0)
        length = min(_int(args, 'length', RENDER_PAGE_CHARS, 1), RENDER_PAGE_CHARS)
        asked = _render_version(args)
        store = self._store
        text, total, version = '', 0, EMPTY_RENDER_VERSION
        with store.transaction(write=False) as cur:
            if store.exists(cur, collection):
                try:
                    text, total, version = store.render(cur, collection, object_id, offset, length)
                except DoorQueryFailure as failure:
                    # A page over the byte cap asked of an older version: the object changed since the reader's
                    # first page (a chunk grew past the cap, say), which the reader restarts on; the cap stands
                    # only for the version it asked. Read alone, the version sends no content
                    if asked is None or failure.kind != KIND_OVERFLOW:
                        raise
                    try:
                        version = store.render_version(cur, collection, object_id)
                    except DoorQueryFailure as caught:
                        # The operation's deadline reached while the version was read is that timeout, which the
                        # transaction ends on (aborted inside a handle's own), never the overflow; a database error
                        # reaches the transaction's handling the same way, by not being caught here. Only another
                        # refusal of the door's own leaves the overflow as the answer
                        if caught.kind == KIND_TIMEOUT:
                            raise
                        raise failure from None
                    if version == asked:
                        raise
        if asked is not None and asked != version:
            raise DocumentChanged(
                'render: the object changed while it was being read (it was replaced, edited, added to or removed '
                'since its first page); read it again from its first page'
            )
        end = offset + length
        return {
            'text': text,
            'offset': offset,
            'total': total,
            'next': end if end < total else None,
            'version': version,
        }

    def _drop(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Drop the collection, its rows and its index."""
        collection = _collection(args)
        store = self._store
        try:
            with store.transaction(write=True) as cur:
                # A table that is not shaped like a collection is refused, in words
                if store.exists(cur, collection):
                    store.check_shape(cur, collection, 'drop')
                store.drop(cur, collection)
        finally:
            self._forget_setup(collection)
        self._ensured_metric.pop(collection.lower(), None)
        return {}

    def _begin(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Open the handle's own transaction: every operation after it runs inside it until commit or rollback.

        It lets a node slice one write over the caps (an upsert in several
        calls) and keep it all-or-nothing, as ``rocketride_vector``'s one
        psycopg2 transaction was. It takes one of the target's
        ``MAX_OPEN_TRANSACTIONS`` slots, counted with the database door's.
        The first write of a collection in it reads the setup record; its
        later slices reuse that (:meth:`_control`).
        """
        self._txn_control.clear()
        self._store.begin()
        return {'inTransaction': True}

    def _commit(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Commit the handle's own transaction (an aborted one is rolled back: ``aborted_commit``)."""
        try:
            self._store.commit()
        finally:
            self._txn_control.clear()
        return {'inTransaction': False}

    def _rollback(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Roll back the handle's own transaction."""
        try:
            self._store.rollback()
        finally:
            self._txn_control.clear()
        return {'inTransaction': False}


__all__ = [
    'ABORTED_COMMIT',
    'CANCELLED_IN_TRANSACTION',
    'CHUNK_COLUMNS',
    'DEFAULT_HNSW_EF_CONSTRUCTION',
    'DEFAULT_HNSW_M',
    'EF_SEARCH_RANGE',
    'FETCH_BATCH',
    'FETCH_ROW_THRESHOLD',
    'HNSW_MAX_DIMS',
    'LOST',
    'MAX_VECTOR_TIMEOUT',
    'MAX_DIMS',
    'METRICS',
    'METRIC_ALIASES',
    'NOT_COMMITTED',
    'NO_TRANSACTION_OPEN',
    'OPCLASSES',
    'PG_CONNECT_FAILED',
    'PG_SQL',
    'RENDER_PAGE_CHARS',
    'ROW_KEYS',
    'SETUPS',
    'SETUP_CACHE_LIMIT',
    'SETUP_TTL',
    'SQLITE_MAX_CHUNKS',
    'SQLITE_MAX_LENGTH',
    'SQLITE_OPEN_FAILED',
    'SQLITE_PROGRESS_STEPS',
    'SQLITE_SQL',
    'TRANSACTION_ABORTED',
    'TRANSACTION_ABORTED_NOW',
    'TRANSACTION_ALREADY_OPEN',
    'VALID_COLLECTION',
    'VectorBackend',
    'decode_embedding',
    'distances',
    'encode_embedding',
    'score_of',
]
