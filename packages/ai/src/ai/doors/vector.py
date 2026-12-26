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
The vector door's backend: one ``self.vector`` handle's connection to its target.

A small store of embedded chunks for a pipeline. A collection is a table in
the scope's database, named after the collection, with the layout
``rocketride_vector`` has always written (C10): the same columns, the same
HNSW index, and the same setup record (objectId ``schema``, deleted, holding
the collection's vector size and model name). A collection a node built
before the door is read by the door unchanged, and the other way round.

Two dialects, one surface (:class:`VectorBackend`):

- ``postgresql``: pgvector, through psycopg2, connected straight to the
  target. The statements are ``rocketride_vector``'s (:data:`PG_SQL`).
- ``sqlite``: the owner's SQLite file, the one the database door opens. The
  embedding is a little-endian float32 blob, and ``search`` ranks the
  filtered rows with numpy, as pgvector's exact search scores them.

Each operation is a transaction of its own, committed when it succeeds and
rolled back when it fails; between ``begin`` and ``commit``/``rollback`` it
runs in a savepoint of the handle's one transaction instead. A reply holds at
most :data:`~.backend.MAX_REPLY_BYTES` (a larger one is refused as
``overflow``, never cut), and a statement runs at most
:data:`~.backend.OPERATION_SECONDS` (PostgreSQL's ``statement_timeout``,
SQLite's progress handler; past it, ``timeout``).

An embedding travels as base64 of little-endian float32 both ways. A
collection name must match :data:`VALID_COLLECTION` before it is put into a
statement; every value is a bound parameter.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import math
import re
import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

import numpy as np
from pydantic import ValidationError
from sqlalchemy.engine import make_url

from ai.common.schema import DocFilter
from ai.common.store import CONTROL_OBJECT_ID
from ai.common.store.pgvector_store import MIN_SIMILARITY_SCORE

from . import sqlite_guard
from .backend import (
    DIALECTS,
    KIND_ABORTED,
    KIND_ABORTED_COMMIT,
    KIND_LOST,
    KIND_NO_TRANSACTION,
    KIND_NOT_COMMITTED,
    KIND_OVERFLOW,
    KIND_QUERY,
    KIND_TIMEOUT,
    MAX_REPLY_BYTES,
    MAX_ROWS,
    OPERATION_SECONDS,
    DoorConnectFailure,
    DoorQueryFailure,
    DoorRefusal,
    Target,
    pg_connect_args,
    reply_bytes,
)

_log = logging.getLogger(__name__)

# ==== Names and limits =======================================================

#: A collection name: an unquoted PostgreSQL identifier, as ``rocketride_vector``'s
#: ``IValidator.VALID_TABLE`` has it (letters, digits, underscores; at most 63).
VALID_COLLECTION = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,62}$')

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

#: The most characters one ``render`` page holds: a character is at most 4 bytes of a reply (UTF-8; 12 as two
#: ``\\u`` escapes), so a page always fits one reply.
RENDER_PAGE_CHARS = MAX_REPLY_BYTES // 16

#: A ``render`` version as a request carries it: the object's row count, a dot, and 32 lowercase hex digits.
#: Only ever compared as a string with the version a page computes, never parsed and never put into SQL.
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

#: The SQL score expression for each metric, using pg_catalog-qualified operators (for ``_search_keep``).
_PG_SCORE = {
    'cosine': '1::pg_catalog.float8 OPERATOR(pg_catalog.-) distance',
    'l2': '1::pg_catalog.float8 OPERATOR(pg_catalog./) (1::pg_catalog.float8 OPERATOR(pg_catalog.+) distance)',
    'ip': 'OPERATOR(pg_catalog.-) distance',
}

#: The operations' default page sizes (interface §1.5), used when neither the argument nor the filter names one.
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

#: A stored row's keys on the wire, by the column name the database reports (Postgres folds unquoted names to
#: lower case): ``_convertToDocs``'s key map, plus ``content`` and ``embedding``. A column outside it is not returned.
ROW_KEYS = {name.lower(): name for name in ('id',) + CHUNK_COLUMNS}

#: Every column a collection's table has: a table without one of them is not a collection, and the vector door
#: neither drops nor counts it.
COLLECTION_COLUMNS = ('id',) + CHUNK_COLUMNS

#: The SQLite table that records each collection's metric (the one fact Postgres keeps in its index's operator
#: class). Its quoted name holds a dot, so no collection can be called it.
SQLITE_META_TABLE = '"rocketride.vector"'

#: SQLite virtual-machine steps between two looks at the operation's deadline.
SQLITE_PROGRESS_STEPS = 1000

#: Seconds a PostgreSQL connect may take.
CONNECT_SECONDS = 10

#: The largest whole number either database holds (a 64-bit signed integer); a larger argument is refused.
_MAX_INT = 2**63 - 1

#: The savepoint one operation runs in inside the handle's own transaction.
_OP_SAVEPOINT = 'rr_vector_op'

# The sentences a node is told. A connect failure is fixed text: never the driver's, which names the host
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
PGVECTOR_MISSING = (
    "the pgvector extension is not installed in this database, which the vector node needs; the database's "
    'operator installs it (CREATE EXTENSION vector) in that database, then the node works as it is'
)
_TOO_LARGE = (
    f'The result is larger than {MAX_REPLY_BYTES} bytes, the most one vector door reply holds: nothing of it was '
    'returned. Ask for fewer rows (a smaller limit), or leave the embeddings out.'
)
_TOO_MANY_ROWS = f'the result is over the vector door cap of {MAX_ROWS} rows'
_NUMBER_TOO_LARGE = 'a number in the arguments is larger than a 64-bit integer'

# ==== The statements =========================================================

#: The Postgres statements: ``rocketride_vector.py``'s ``SQL_QUERIES`` and ``pgvector_store.py``'s ``SEARCH_SQL``,
#: but ``search_keyword`` (it gains ``get_documents``'s stable order and an OFFSET) and ``semantic_search_exact``
#: (its filter and order name pg_catalog's operators). The door's own catalog and lock SQL names every operator,
#: function and catalog relation in pg_catalog.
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
    # The rows render joins and versions: every row of the object's chunkId window, in id order
    'render_rows': 'SELECT id, chunkId, content FROM {collection} WHERE objectId = %s AND chunkId >= %s AND chunkId < %s ORDER BY id',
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

#: The SQLite statements: the Postgres ones in SQLite's words. ``= ANY(%s)`` becomes a ``json_each`` of one bound
#: JSON array, ``DISTINCT ON`` a window, ``OFFSET x LIMIT y`` ``LIMIT y OFFSET x``, and ``vector(n)`` a BLOB.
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
    'render_rows': 'SELECT id, chunkId, content FROM {collection} WHERE objectId = ? AND chunkId >= ? AND chunkId < ? ORDER BY id',
    # Only a blob of the collection's width is read whole (length() reads no blob)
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

#: SQLite connection pragmas: the OSS database plan's three, plus a case-sensitive LIKE so ``keyword`` matches as
#: Postgres's LIKE does.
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
    """An embedding as the wire carries it: base64 of the vector as little-endian float32."""
    return base64.b64encode(np.asarray(vector, dtype='<f4').tobytes()).decode('ascii')


def decode_embedding(value: Any, name: str = 'embedding') -> np.ndarray:
    """An embedding the wire carries, as float32; a ValueError for anything but base64 of finite float32 values."""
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
    """A stored embedding as the wire carries it: Postgres sends pgvector's text form (``[1,2,3]``), SQLite the blob."""
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        return base64.b64encode(raw).decode('ascii') if len(raw) % 4 == 0 else None
    if isinstance(value, str):
        body = value.strip().strip('[]').strip()
        return encode_embedding(np.array(body.split(','), dtype=np.float32) if body else [])
    return encode_embedding(value)


def _pg_vector(vector: np.ndarray) -> str:
    """An embedding as pgvector's text form; every float32 value round-trips exactly."""
    return '[' + ','.join(repr(value) for value in vector.astype(np.float64).tolist()) + ']'


# ==== Arguments ==============================================================

_MISSING = object()

#: PostgreSQL's identifier length (NAMEDATALEN - 1): a longer name is cut to it.
PG_MAX_IDENTIFIER = 63


def pg_relation(collection: str) -> str:
    """
    A validated collection's table as the PostgreSQL statements name it: ``public."<name folded to lower case>"``.

    Quoted, so a reserved word (``user``) is still a table's; in ``public``, the schema the existence check reads,
    so no name resolves through the search_path elsewhere; folded first, as PostgreSQL folded the unquoted name
    ``rocketride_vector`` wrote.
    """
    return 'public."' + collection.lower() + '"'


def hnsw_index_name(collection: str) -> str:
    """
    The name of a new collection's HNSW index: ``<collection>_embedding_hnsw`` when that fits 63 characters.

    A longer name would be cut by PostgreSQL, for a 63-character collection to the table's own name, and
    ``CREATE INDEX IF NOT EXISTS`` would skip it. So a name that does not fit is the collection's first 38
    characters, 10 hex characters of a hash of its folded name, and ``_hnsw``.
    """
    name = f'{collection}_embedding_hnsw'
    if len(name) <= PG_MAX_IDENTIFIER:
        return name
    digest = hashlib.sha256(collection.lower().encode('ascii')).hexdigest()[:10]
    return f'{collection[:38]}_{digest}_hnsw'


def _collection(args: Dict[str, Any]) -> str:
    """The validated ``collection`` argument: the only name ever put into a statement."""
    name = args.get('collection')
    if not isinstance(name, str) or not VALID_COLLECTION.fullmatch(name):
        raise ValueError(
            f'Invalid collection name: {name!r}. Must be a valid PostgreSQL identifier '
            '(letters, digits, underscores; max 63 chars).'
        )
    return name


def _refuse_pragma_name(collection: str) -> None:
    """
    Refuse a new collection whose name the doors' SQLite guard will not read (``pragma_stats``, say).

    The guard's own authorizer decides, so the rule is never a copy of its list. Refused on both dialects: a
    collection moves between OSS (SQLite) and SaaS (Postgres) unchanged.
    """
    if sqlite_guard.authorizer(sqlite3.SQLITE_READ, collection, 'id', 'main', None) == sqlite3.SQLITE_DENY:
        raise DoorRefusal(
            f'the collection name {collection!r} is the name of an SQLite pragma function, which the doors never '
            'read on SQLite; a collection must be readable on SQLite and on Postgres alike, so choose another name'
        )


def _int(args: Dict[str, Any], key: str, default: Any, lo: int, hi: Optional[int] = None) -> Any:
    """An integer argument within ``[lo, hi]``; ``default`` when absent or None."""
    value = args.get(key, None)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f'{key} must be an integer')
    if abs(value) > _MAX_INT:
        raise ValueError(f'{key} is larger than a 64-bit integer')
    if value < lo or (hi is not None and value > hi):
        raise ValueError(f'{key} must be between {lo} and {hi}' if hi is not None else f'{key} must be at least {lo}')
    return value


def _bool(args: Dict[str, Any], key: str, default: bool) -> bool:
    """A boolean argument; ``default`` when absent or None."""
    value = args.get(key, None)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ValueError(f'{key} must be true or false')
    return value


def _optional_str(args: Dict[str, Any], key: str) -> Optional[str]:
    """A string argument, or None when absent or None."""
    value = args.get(key, None)
    if value is not None and not isinstance(value, str):
        raise ValueError(f'{key} must be a string')
    return value


def _number(args: Dict[str, Any], key: str) -> Optional[float]:
    """A finite number argument, or None when absent or None."""
    value = args.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f'{key} must be a number')
    try:
        number = float(value)
    except OverflowError:
        # 10**400 is valid JSON, and float() of it overflows
        raise ValueError(f'{key} must be a number a float can hold') from None
    if not math.isfinite(number):
        raise ValueError(f'{key} must be a number')
    return number


def _metric(value: Any, key: str = 'metric') -> str:
    """A metric's canonical name: ``cosine``, ``l2`` or ``ip`` (``inner_product`` is ``ip``)."""
    if not isinstance(value, str):
        raise ValueError(f'{key} must be cosine, l2 or inner_product')
    metric = METRIC_ALIASES.get(value.lower(), value.lower())
    if metric not in METRICS:
        raise ValueError(f'{key} must be cosine, l2 or inner_product')
    return metric


def _refuse_setup_record_id(object_id: str, where: str) -> None:
    """Refuse a document id that is the setup record's: only ``ensure`` writes it, and every write checks against it."""
    if object_id == CONTROL_OBJECT_ID:
        raise ValueError(f"{where} {CONTROL_OBJECT_ID!r} is reserved for the collection's setup record")


def _object_ids(args: Dict[str, Any], key: str = 'objectIds') -> List[str]:
    """A list-of-strings argument of document ids, never the setup record's."""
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
    """The ``filter`` argument as a ``DocFilter``; an empty filter when absent."""
    try:
        return DocFilter.model_validate(_raw_filter(args))
    except ValidationError as exc:
        # The field names only: the error's own text repeats the values
        names = ', '.join('.'.join(str(part) for part in err.get('loc', ())) for err in exc.errors())
        raise ValueError(f'filter is not a DocFilter (check {names or "its fields"})') from None


def _limit(args: Dict[str, Any], default: int, *, unbounded: bool) -> Optional[int]:
    """
    The page size: the ``limit`` argument, else the filter's ``limit``, else ``default``.

    None (from either) is no limit where ``unbounded`` (the result then overflows past :data:`MAX_ROWS`), as a
    ``DocFilter`` with ``limit=None`` meant to ``rocketride_vector``; elsewhere it gives ``default``.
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
    """The rows to skip: the ``offset`` argument, else the filter's ``offset``, else 0."""
    if args.get('offset') is not None:
        return _int(args, 'offset', 0, 0)
    return _int(_raw_filter(args), 'offset', 0, 0)


def _render_version(args: Dict[str, Any]) -> Optional[str]:
    """``render``'s ``version`` argument, None when absent; exactly what a page answers (:data:`RENDER_VERSION`)."""
    value = args.get('version', None)
    if value is None:
        return None
    if not isinstance(value, str) or not RENDER_VERSION.fullmatch(value):
        raise ValueError(
            'version must be the version a render page answered: a row count and 32 hex digits joined by a dot'
        )
    return value


def _chunk_row(chunk: Any, index: int, dims: int, model: str) -> Dict[str, Any]:
    """
    One wire chunk as a row of :data:`CHUNK_COLUMNS`, for a collection of ``dims`` and ``model`` (``addChunks``).

    A field the chunk leaves out is NULL, but ``isDeleted`` (False; an explicit null stays NULL), ``vectorSize``
    (the embedding's length) and ``modelName`` (``''``). A ``vectorSize`` given must be the collection's, and a
    ``modelName`` given its model when it has one. The objectId is never the setup record's.
    """
    where = f'chunks[{index}]'
    if not isinstance(chunk, dict):
        raise ValueError(f'{where} must be an object')

    def field(key: str, kind: type, required: bool = False) -> Any:
        """One field of the chunk, of its type; None when it is not there."""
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

    # Step 1: the identity and the embedding, checked against the collection's size and model
    object_id = field('objectId', str, required=True)
    _refuse_setup_record_id(object_id, f'{where}.objectId')
    chunk_id = field('chunkId', int, required=True)
    embedding = decode_embedding(chunk.get('embedding'), f'{where}.embedding')
    if len(embedding) != dims:
        raise DoorRefusal(
            f'The collection uses a vector size of {dims} but the document has {len(embedding)} vector size'
        )
    vector_size = field('vectorSize', int)
    if vector_size is not None and vector_size != dims:
        raise DoorRefusal(f"{where}.vectorSize is {vector_size}, but the collection's vectors have {dims} dimensions")
    model_name = field('modelName', str)
    # '' names no model (what a chunk read back carries when it was written without one), as a missing one does
    if model_name and model and model_name != model:
        raise DoorRefusal(f'{where}.modelName is {model_name!r}, but the collection was embedded with {model!r}')
    # Step 2: the row, as addChunks wrote it
    return {
        'content': field('content', str),
        'objectId': object_id,
        'nodeId': field('nodeId', str),
        'parent': field('parent', str),
        'permissionId': field('permissionId', int),
        'isDeleted': False if 'isDeleted' not in chunk else field('isDeleted', bool),
        'chunkId': chunk_id,
        'isTable': field('isTable', bool),
        'tableId': field('tableId', int),
        'vectorSize': len(embedding) if vector_size is None else vector_size,
        'modelName': '' if model_name is None else model_name,
        'embedding': embedding,
    }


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

    The embedding is base64 float32 and only there when the call asked for it (``withEmbeddings``); SQLite's 0/1
    booleans are booleans; a NULL column is ``None``.
    """
    out: Dict[str, Any] = {}
    for name, value in record.items():
        key = ROW_KEYS.get(name.lower())
        if key is None or (key == 'embedding' and not with_embeddings):
            continue
        if key == 'embedding':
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
    Score rows (n x dims) against the query the way pgvector's operators do, one float64 distance per row.

    ``cosine`` (``<=>``: 1 - cosine similarity, NaN for a zero vector), ``l2`` (``<->``) or ``ip`` (``<#>``: the
    negative inner product).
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


def _search_keep(metric: str, floor: float = MIN_SIMILARITY_SCORE) -> str:
    """The rows a hybrid search's meaning list keeps: finite distance and score at least ``floor``."""
    return (
        f"(distance OPERATOR(pg_catalog.<) 'Infinity'::pg_catalog.float8) AND "
        f"(({_PG_SCORE[metric]}) OPERATOR(pg_catalog.>=) '{float(floor)!r}'::pg_catalog.float8)"
    )


def _capped(rows: List[Any]) -> List[Any]:
    """``rows`` when there are at most :data:`MAX_ROWS`; an overflow otherwise."""
    if len(rows) > MAX_ROWS:
        raise DoorQueryFailure(KIND_OVERFLOW, _TOO_MANY_ROWS)
    return rows


def _md5(data: bytes) -> Any:
    """An md5 of ``data``: a fingerprint, guarding no secret."""
    return hashlib.md5(data, usedforsecurity=False)


def _place_text(chunk_id: Any) -> str:
    """
    A row's chunkId as the version writes it: an integer in decimal; NULL ``''``.

    SQLite keeps a fraction a write stored in its INTEGER column (0.25): it is written in full (``repr``), never
    cut, or two rows that swap 0.25 and 0.75 would hash alike.
    """
    if chunk_id is None:
        return ''
    if isinstance(chunk_id, float):
        return str(int(chunk_id)) if chunk_id.is_integer() else repr(chunk_id)
    return str(chunk_id)


def _version(rows: Sequence[Tuple[Any, Any, Any]]) -> str:
    """
    An object's ``render`` version: ``"<row count>.<digest>"`` of its ``(id, chunkId, content)`` rows.

    Each row hashes as md5 of ``"<id>:<chunkId>:<md5 hex of its content's UTF-8>"`` (a NULL content as ``''``),
    and the digest is the md5 of those hashes joined by commas in id order. So it changes when any row is added,
    removed or edited in place, and when two rows swap their content or their chunkIds.
    """
    if not rows:
        return EMPTY_RENDER_VERSION
    hashes = []
    for row_id, chunk_id, content in sorted(rows, key=lambda row: int(row[0])):
        if content is None:
            data = b''
        elif isinstance(content, bytes):
            data = content
        else:
            data = str(content).encode('utf-8', 'surrogatepass')
        hashes.append(_md5(f'{int(row_id)}:{_place_text(chunk_id)}:{_md5(data).hexdigest()}'.encode('ascii')))
    return f'{len(rows)}.{_md5(",".join(item.hexdigest() for item in hashes).encode("ascii")).hexdigest()}'


class DocumentChanged(DoorRefusal):
    """A ``render`` page refused because its object changed since the version the request carries; it has no text."""

    kind = KIND_DOCUMENT_CHANGED


# ==== Failures ===============================================================


def _timed_out() -> str:
    """The words of a statement stopped at its limit: they name the limit."""
    return f'the vector operation ran past {OPERATION_SECONDS:g} seconds, the longest a vector door operation may run'


def _pg_message(exc: Exception) -> str:
    """The server's primary message: never the statement, its values or the connection's details."""
    diag = getattr(exc, 'diag', None)
    primary = getattr(diag, 'message_primary', None) if diag is not None else None
    # The vector extension missing (42704 on the type): what is missing and where it is fixed
    if primary and getattr(exc, 'pgcode', None) == '42704' and '"vector"' in primary:
        return f'{primary}: {PGVECTOR_MISSING}'
    if primary:
        return primary
    if exc.__class__.__name__ in ('OperationalError', 'InterfaceError'):
        return 'the vector database connection was lost'
    return 'the vector database refused the operation'


def _sqlite_words(exc: BaseException) -> str:
    """SQLite's own message, its first line only (it never holds the statement)."""
    text = str(exc)
    return text.splitlines()[0] if text else 'database error'


def _libpq_dsn(url: str) -> str:
    """A SQLAlchemy URL as libpq reads it: the driver dropped from the scheme (``postgresql+psycopg2``)."""
    scheme, sep, rest = url.partition('://')
    if sep and '+' in scheme:
        return scheme.split('+', 1)[0] + '://' + rest
    return url


def _psycopg2() -> Any:
    """The psycopg2 module, imported when the first Postgres handle needs it."""
    import psycopg2  # noqa: PLC0415 - only a Postgres target needs the driver

    return psycopg2


# ==== The backend ============================================================


class VectorBackend:
    """
    One ``self.vector`` handle's connection to its target; nothing connects until its first operation.

    The operations, as ``vec.<op>`` names them. A chunk sent is ``{objectId, chunkId, content, embedding,
    parent, nodeId, permissionId, isTable, tableId}``, optionally ``isDeleted``, ``vectorSize`` and ``modelName``.
    A row returned is the whole stored row (with ``id``), its ``embedding`` only with ``withEmbeddings: true``. A
    ``filter`` is ``DocFilter.model_dump(mode='json')``; an operation's own ``limit``/``offset`` wins over the
    filter's, and a None limit is unbounded (up to :data:`MAX_ROWS`).

    ===========  ====================================================  =============================================
    Op           Arguments                                             Reply body
    ===========  ====================================================  =============================================
    ensure       collection, dims, metric='cosine', model='',          {created, dims, metric, model}
                 index={m, efConstruction}, keywords=False
    info         collection, count=False                               {exists, dims, model, metric, setupRows,
                                                                       count (only when asked)}
    upsert       collection, chunks, model?                            {written}
    search       collection, embedding, limit=10, filter, minScore,    {rows: [row + distance + score]}
                 exactRetryBelow, efSearch, metric, withEmbeddings
    hybrid       collection, text, embedding, limit=10, filter,        {rows: [row + score + keywordRank +
                 minScore, efSearch, metric, withEmbeddings=False,      meaningRank]}
                 ranking='standard'
    keyword      collection, text, limit=10, offset=0, filter,         {rows: [row]}
                 withEmbeddings
    get          collection, filter, limit=100, offset=0,              {rows: [row]}
                 withEmbeddings
    delete       collection, objectIds                                 {deleted}
    set_deleted  collection, objectIds, deleted                        {updated}
    list         collection, parent, deleted=False, offset=0,          {items: [{objectId, parent, chunks}], total,
                 limit=100, after, pathPrefix                        after, pathPrefix when given}
    paths        collection, parent, offset=0, limit=1000              {paths: {parent: objectId}}
    render       collection, objectId, offset=0, length?, version?     {text, offset, total, next, version}
    drop         collection                                            {}
    begin        -                                                     {inTransaction: true}
    commit       -                                                     {inTransaction: false}
    rollback     -                                                     {inTransaction: false}
    ===========  ====================================================  =============================================

    A ``render`` page asked with a ``version`` that is no longer the object's is refused with the kind
    ``document_changed`` (:class:`DocumentChanged`), so a reader of many pages never joins two versions.
    """

    def __init__(self, target: Target) -> None:
        """Bind the handle to its target; a dialect this door does not serve is refused."""
        if target.dialect not in DIALECTS:
            raise DoorRefusal(f'the vector door does not serve a {target.dialect!r} database')
        self.dialect = target.dialect
        self._postgres = target.dialect == 'postgresql'
        self._url = target.url
        self._key = target.key
        self._sql = PG_SQL if self._postgres else SQLITE_SQL
        self._ph = '%s' if self._postgres else '?'
        self._conn: Any = None
        self._closed = False
        # The handle's own transaction (begin): open, and aborted by a database failure inside it
        self._outer = False
        self._aborted = False
        # SQLite's statement deadline, which the progress handler reads; whether pgvector scans iteratively
        self._deadline: Optional[float] = None
        self._iterative_scan: Optional[bool] = None
        # The metric each collection was last ensured with on this handle: what a search scores by when it names
        # none and the collection records none (a Postgres collection wider than HNSW_MAX_DIMS has no index)
        self._ensured_metric: Dict[str, str] = {}

    @property
    def in_transaction(self) -> bool:
        """Whether the handle's own transaction (``begin``) is open; outside one every operation is its own."""
        return self._outer

    def call(self, op: str, args: Dict[str, Any], data: Optional[bytes]) -> Tuple[Dict[str, Any], Optional[bytes]]:
        """
        Run one operation (see the class's table); the reply body and no payload.

        Raises ``DoorRefusal`` for a refusal for the user, ``DoorQueryFailure`` for the database's failure or a
        bound (``overflow``, ``timeout``), ``ValueError`` for arguments not of the operation's shape.
        """
        # Step 1: the operation is one of ours, its arguments an object, and the handle open
        handler = self._OPS.get(op)
        if handler is None:
            raise DoorRefusal(f'the vector door has no operation {op!r}')
        if not isinstance(args, dict):
            raise ValueError('the arguments must be an object')
        if self._closed:
            raise DoorRefusal('this vector handle is closed')
        # Step 2: run it
        body = handler(self, args)
        # Step 3: measured as the service measures it; past the limit nothing is returned and the node is told why
        if reply_bytes(body) > MAX_REPLY_BYTES:
            raise DoorQueryFailure(KIND_OVERFLOW, _TOO_LARGE)
        return body, None

    def cancel(self) -> None:
        """Interrupt the running operation's statement from another thread; never raises."""
        conn = self._conn
        try:
            if conn is not None:
                (conn.cancel if self._postgres else conn.interrupt)()
        except Exception as exc:  # noqa: BLE001 - a connection already gone has nothing to cancel
            _log.debug('vector door: cancel failed (%s)', type(exc).__name__)

    def close(self) -> None:
        """Close the connection, which rolls back an open transaction; idempotent, never raises."""
        self._closed = True
        self._drop_connection()

    # ---- The operations -------------------------------------------------------

    def _ensure(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Create the collection when absent; refuse an existing one whose dims or model differ."""
        # Step 1: the arguments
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
        # pgvector needs ef_construction >= 2 * m, or CREATE INDEX fails (rocketride_vector's rule)
        ef_construction = max(ef_construction, 2 * m)
        with self._unit(write=True) as cur:
            # Step 2: two ensures of one name wait for each other (SQLite's BEGIN IMMEDIATE already does)
            if self._postgres:
                cur.execute(PG_SQL['lock_collection'], (f'rocketride.vector:{collection.lower()}',))
            # Step 3: an existing collection must be of the same size and model
            if self._exists(cur, collection):
                have_dims, have_model = self._control(cur, collection)
                if have_dims != dims:
                    raise DoorRefusal(
                        f'the collection {collection} holds vectors of {have_dims} dimensions, not {dims}'
                    )
                if have_model != model:
                    raise DoorRefusal(f'the collection {collection} was embedded with {have_model!r}, not {model!r}')
                if keywords and not self._has_keywords(cur, collection):
                    raise DoorRefusal(_no_keywords(collection))
                have_metric = self._recorded_metric(cur, collection) or self._ensured_metric.get(
                    collection.lower(), metric
                )
                self._ensured_metric[collection.lower()] = have_metric
                return {'created': False, 'dims': have_dims, 'metric': have_metric, 'model': have_model}
            # Step 4: a new one: the table, what scores it, and its setup record
            _refuse_pragma_name(collection)
            self._create(cur, collection, dims, metric, m, ef_construction, keywords)
            self._insert(cur, collection, [_control_row(dims, model)])
        self._ensured_metric[collection.lower()] = metric
        return {'created': True, 'dims': dims, 'metric': metric, 'model': model}

    def _info(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Whether the collection exists, its dims, model and metric, its setup records, and on request its row count.

        A read never refuses a collection for having no setup record or several, as the node's ``pg_tables``
        check never did.
        """
        collection = _collection(args)
        with_count = _bool(args, 'count', False)
        with self._unit(write=False) as cur:
            # Step 1: an absent collection
            if not self._exists(cur, collection):
                body: Dict[str, Any] = {'exists': False, 'dims': 0, 'model': '', 'metric': None, 'setupRows': 0}
                return {**body, 'count': 0} if with_count else body
            # Step 2: a table that is not shaped like a collection is not counted, in words
            if with_count:
                self._check_shape(cur, collection, 'count')
            # Step 3: the first setup record, how many there are, and the metric the collection records
            cur.execute(self._format('setup_record', collection), (CONTROL_OBJECT_ID,))
            dims, model, setup_rows = cur.fetchone() or (0, '', 0)
            metric = self._recorded_metric(cur, collection) or self._ensured_metric.get(collection.lower())
            body = {
                'exists': True,
                'dims': int(dims or 0),
                'model': model or '',
                'metric': metric,
                'setupRows': int(setup_rows),
            }
            if with_count:
                cur.execute(self._format('count_documents', collection))
                body['count'] = int(cur.fetchone()[0])
            return body

    def _upsert(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Write chunks in one unit; only an object whose chunk 0 is in the batch is replaced (``addChunks``)."""
        # Step 1: the arguments
        collection = _collection(args)
        chunks = args.get('chunks')
        if not isinstance(chunks, list):
            raise ValueError('chunks must be a list')
        if len(chunks) > MAX_UPSERT_CHUNKS:
            raise ValueError(f'chunks holds {len(chunks)}; one upsert takes at most {MAX_UPSERT_CHUNKS}')
        model = _optional_str(args, 'model')
        if not chunks:
            return {'written': 0}
        with self._unit(write=True) as cur:
            # Step 2: the collection, and its one setup record, read from the database every write
            if not self._exists(cur, collection):
                raise DoorRefusal(f'the collection {collection} does not exist; ensure it first')
            dims, have_model = self._control(cur, collection)
            if model is not None and model != have_model:
                raise DoorRefusal(f'The collection uses {have_model} but the document was encoded with {model}')
            # Step 3: every chunk is checked before anything is written
            rows = [_chunk_row(chunk, index, dims, have_model) for index, chunk in enumerate(chunks)]
            # Step 4: the objects whose chunk 0 the batch holds start over, then every chunk is inserted
            replace = list(dict.fromkeys(row['objectId'] for row in rows if row['chunkId'] == 0))
            if replace:
                cur.execute(self._format('delete_by_object_ids', collection), (self._array(replace),))
            self._insert(cur, collection, rows)
        return {'written': len(rows)}

    def _search(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """The rows nearest an embedding, nearest first, each with its distance and score."""
        # Step 1: the arguments
        collection = _collection(args)
        query = decode_embedding(args.get('embedding'))
        limit = _limit(args, DEFAULT_SEARCH_LIMIT, unbounded=True)
        doc_filter = _filter(args)
        min_score = _number(args, 'minScore')
        retry_below = _number(args, 'exactRetryBelow')
        ef_search = _int(args, 'efSearch', None, *EF_SEARCH_RANGE)
        requested = None if args.get('metric') is None else _metric(args['metric'])
        with_embeddings = _bool(args, 'withEmbeddings', False)
        with self._unit(write=False) as cur:
            if not self._exists(cur, collection):
                return {'rows': []}
            # Step 2: the metric: the argument, the collection's record, this handle's ensure, cosine last
            metric = (
                requested
                or self._recorded_metric(cur, collection)
                or self._ensured_metric.get(collection.lower())
                or 'cosine'
            )
            # Step 3: the dialect's search
            search = self._search_pg if self._postgres else self._search_sqlite
            hits = search(cur, collection, query, metric, doc_filter, limit, retry_below, ef_search, with_embeddings)
        # Step 4: the node's own minimum score, then the row cap
        return {'rows': _capped([row for row in hits if min_score is None or row['score'] >= min_score])}

    def _hybrid(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Ranked hybrid search: rows holding ``text``'s words and rows nearest ``embedding``, merged by rank."""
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
        with_embeddings = _bool(args, 'withEmbeddings', False)
        if not self._postgres:
            raise DoorRefusal(KEYWORDS_NEED_POSTGRES)
        with self._unit(write=False) as cur:
            if not self._exists(cur, collection):
                return {'rows': []}
            if not self._has_keywords(cur, collection):
                raise DoorRefusal(_no_keywords(collection))
            metric = (
                requested
                or self._recorded_metric(cur, collection)
                or self._ensured_metric.get(collection.lower())
                or 'cosine'
            )
            rows = self._hybrid_pg(
                cur, collection, text, query, metric, doc_filter, limit, floor, ef_search, with_embeddings, ranking
            )
        return {'rows': rows}

    def _keyword(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """The rows whose content holds ``text`` (SQL LIKE, case-sensitive), one page, by objectId, chunkId and id."""
        collection = _collection(args)
        text = args.get('text')
        if not isinstance(text, str):
            raise ValueError('text must be a string')
        limit = _limit(args, DEFAULT_SEARCH_LIMIT, unbounded=True)
        offset = _offset(args)
        doc_filter = _filter(args)
        with_embeddings = _bool(args, 'withEmbeddings', False)
        with self._unit(write=False) as cur:
            if not self._exists(cur, collection):
                return {'rows': []}
            # The filter joins the LIKE with AND; one past the cap is read, so an overflow is seen
            where_sql, params = self._where(doc_filter)
            where_clause = ('AND ' + where_sql.split('WHERE ', 1)[1]) if where_sql else ''
            statement = self._format('search_keyword', collection, where_clause=where_clause)
            values = [f'%{text}%', *params, MAX_ROWS + 1 if limit is None else limit, offset]
            rows = self._rows(cur, statement, values, lambda record: _row_out(record, with_embeddings))
        return {'rows': _capped(rows)}

    def _get(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """The rows matching a filter, by objectId, chunkId and id."""
        collection = _collection(args)
        doc_filter = _filter(args)
        limit = _limit(args, DEFAULT_GET_LIMIT, unbounded=True)
        offset = _offset(args)
        with_embeddings = _bool(args, 'withEmbeddings', False)
        with self._unit(write=False) as cur:
            if not self._exists(cur, collection):
                return {'rows': []}
            where_sql, params = self._where(doc_filter)
            statement = self._format('get_documents', collection, where_clause=where_sql)
            values = [*params, MAX_ROWS + 1 if limit is None else limit, offset]
            rows = self._rows(cur, statement, values, lambda record: _row_out(record, with_embeddings))
        return {'rows': _capped(rows)}

    def _delete(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Delete every chunk of the objects named."""
        collection = _collection(args)
        object_ids = _object_ids(args)
        if not object_ids:
            return {'deleted': 0}
        with self._unit(write=True) as cur:
            if not self._exists(cur, collection):
                return {'deleted': 0}
            cur.execute(self._format('delete_by_object_ids', collection), (self._array(object_ids),))
            return {'deleted': max(cur.rowcount, 0)}

    def _set_deleted(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Mark the objects named deleted (True) or active (False); the chunk rows matched."""
        collection = _collection(args)
        object_ids = _object_ids(args)
        deleted = args.get('deleted')
        if not isinstance(deleted, bool):
            raise ValueError('deleted must be true or false')
        if not object_ids:
            return {'updated': 0}
        with self._unit(write=True) as cur:
            if not self._exists(cur, collection):
                return {'updated': 0}
            statement = self._format('mark_deleted' if deleted else 'mark_active', collection)
            cur.execute(statement, (self._array(object_ids),))
            return {'updated': max(cur.rowcount, 0)}

    def _list(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        One item per object, by objectId, in one state, never the setup record; and how many there are.

        ``after`` starts the page behind that objectId and leaves ``total`` alone; ``pathPrefix`` keeps the parents
        that start with exactly that text. An empty one of either is not given. The reply repeats the ones given: a
        server from before them reads neither and lists as if they were not, so without them the caller can tell.
        """
        collection = _collection(args)
        parent = _optional_str(args, 'parent')
        path_prefix = _optional_str(args, 'pathPrefix')
        after = _optional_str(args, 'after')
        deleted = _bool(args, 'deleted', False)
        offset = _int(args, 'offset', 0, 0)
        if after and offset:
            raise ValueError('give after or offset, not both')
        limit = _limit(args, DEFAULT_LIST_LIMIT, unbounded=False)
        applied = {name: value for name, value in (('after', after), ('pathPrefix', path_prefix)) if value}
        with self._unit(write=False) as cur:
            if not self._exists(cur, collection):
                return {'items': [], 'total': 0, **applied}
            # Step 1: _listingFilter: one state of chunks, never the setup record, optionally one parent or prefix
            where_sql = f'isDeleted = {self._ph} AND objectId <> {self._ph}'
            params: List[Any] = [deleted, CONTROL_OBJECT_ID]
            if parent is not None:
                where_sql += f' AND parent = {self._ph}'
                params.append(parent)
            if path_prefix:
                # Not LIKE: % and _ are plain characters here, and SQLite's LIKE ignores ASCII case. Not substr:
                # SQLite's stops at a NUL, which its text may hold
                position = 'strpos' if self._postgres else 'instr'
                where_sql += f' AND {position}(parent, {self._ph}) = 1'
                params.append(path_prefix)
            # Step 2: the page, behind the cursor when there is one, then the count of the whole filter
            page_sql, page_params = where_sql, params
            if after:
                page_sql, page_params = f'{where_sql} AND objectId > {self._ph}', [*params, after]
            cur.execute(
                self._format('list_documents', collection, where_clause=page_sql),
                self._page(page_params, offset, limit),
            )
            items = [{'objectId': o, 'parent': p, 'chunks': int(n)} for o, p, n in cur.fetchall()]
            cur.execute(self._format('count_listed_documents', collection, where_clause=where_sql), params)
            return {'items': items, 'total': int(cur.fetchone()[0]), **applied}

    def _paths(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """One objectId per distinct parent path, keyed by the path (a NULL parent as ``''``); never a deleted row."""
        collection = _collection(args)
        parent = _optional_str(args, 'parent')
        offset = _int(args, 'offset', 0, 0)
        limit = _limit(args, DEFAULT_PATHS_LIMIT, unbounded=False)
        with self._unit(write=False) as cur:
            if not self._exists(cur, collection):
                return {'paths': {}}
            where_sql = f'isDeleted = {self._ph}'
            params: List[Any] = [False]
            if parent is not None:
                where_sql += f' AND parent = {self._ph}'
                params.append(parent)
            cur.execute(
                self._format('get_paths', collection, where_clause=where_sql), self._page(params, offset, limit)
            )
            rows = cur.fetchall()
        return {'paths': {('' if path is None else path): object_id for path, object_id in rows}}

    def _render(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        One page of the object's content: ``{text, offset, total, next, version}``.

        The text is ``render``'s: the chunks of the chunkId window ``[0, RENDER_WINDOW)`` joined in chunkId order,
        a repeated chunkId as its highest id's row, a NULL content as ``''``. ``offset``, ``length`` and ``total``
        count characters (code points), so a page never splits one. ``next`` is the next page's offset, None on the
        last page. ``version`` is the object's (:func:`_version`); a request that carries another is refused
        (:class:`DocumentChanged`) and its text is not sent.
        """
        # Step 1: the arguments
        collection = _collection(args)
        object_id = args.get('objectId')
        if not isinstance(object_id, str):
            raise ValueError('objectId must be a string')
        offset = _int(args, 'offset', 0, 0)
        length = min(_int(args, 'length', RENDER_PAGE_CHARS, 1), RENDER_PAGE_CHARS)
        asked = _render_version(args)
        # Step 2: every row of the object's window, in one statement, so text and version are of one snapshot
        rows: List[Tuple[Any, Any, Any]] = []
        with self._unit(write=False) as cur:
            if self._exists(cur, collection):
                cur.execute(self._format('render_rows', collection), (object_id, 0, RENDER_WINDOW))
                rows = cur.fetchall()
        # Step 3: a page of another version than the reader's first is refused
        version = _version(rows)
        if asked is not None and asked != version:
            raise DocumentChanged(
                'render: the object changed while it was being read (it was replaced, edited, added to or removed '
                'since its first page); read it again from its first page'
            )
        # Step 4: one row per chunkId (the rows come in id order, so the highest id is kept), joined in chunkId order
        latest: Dict[Any, Any] = {}
        for _, chunk_id, content in rows:
            latest[chunk_id] = content
        text = ''.join('' if latest[key] is None else str(latest[key]) for key in sorted(latest))
        end = offset + length
        return {
            'text': text[offset:end],
            'offset': offset,
            'total': len(text),
            'next': end if end < len(text) else None,
            'version': version,
        }

    def _drop(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Drop the collection, its rows and its index; a table that is not a collection is refused."""
        collection = _collection(args)
        with self._unit(write=True) as cur:
            if self._exists(cur, collection):
                self._check_shape(cur, collection, 'drop')
            cur.execute(self._format('drop_collection', collection))
            # SQLite keeps the metric in its own table: forgotten with the collection
            if not self._postgres:
                cur.execute(SQLITE_SQL['meta_exists'])
                if cur.fetchone()[0]:
                    cur.execute(SQLITE_SQL['forget_metric'], (collection.lower(),))
        self._ensured_metric.pop(collection.lower(), None)
        return {}

    def _begin(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Open the handle's own transaction: every operation after it runs inside it until commit or rollback.

        It lets a node slice one write (an upsert in several calls) and keep it all-or-nothing.
        """
        if self._outer:
            raise DoorRefusal(TRANSACTION_ALREADY_OPEN)
        conn = self._connection()
        # psycopg2 opens the transaction at the first statement; SQLite takes the write lock now
        if not self._postgres:
            try:
                conn.execute('BEGIN IMMEDIATE')
            except sqlite3.Error as exc:
                raise DoorQueryFailure(KIND_QUERY, _sqlite_words(exc)) from None
        self._outer, self._aborted = True, False
        return {'inTransaction': True}

    def _commit(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Commit the handle's own transaction; an aborted one is rolled back instead (``aborted_commit``)."""
        # Step 1: there is one, and nothing aborted it
        if not self._outer:
            raise DoorQueryFailure(KIND_NO_TRANSACTION, NO_TRANSACTION_OPEN)
        if self._aborted:
            self._rollback_outer()
            raise DoorQueryFailure(KIND_ABORTED_COMMIT, ABORTED_COMMIT)
        # Step 2: commit; however it ends, the transaction is over
        try:
            if self._postgres:
                self._conn.commit()
            else:
                self._conn.execute('COMMIT')
        except Exception as exc:  # noqa: BLE001 - every commit failure ends the transaction
            lost = self._is_lost(exc)
            if lost:
                self._drop_connection()
            else:
                self._rollback_outer()
            self._outer = False
            raise DoorQueryFailure(KIND_LOST if lost else KIND_NOT_COMMITTED, LOST if lost else NOT_COMMITTED) from None
        self._outer = False
        return {'inTransaction': False}

    def _rollback(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Roll back the handle's own transaction, aborted or not."""
        if not self._outer:
            raise DoorQueryFailure(KIND_NO_TRANSACTION, NO_TRANSACTION_OPEN)
        self._rollback_outer()
        return {'inTransaction': False}

    # The operations by name, as call() looks them up
    _OPS: Dict[str, Callable[['VectorBackend', Dict[str, Any]], Dict[str, Any]]] = {
        'ensure': _ensure,
        'info': _info,
        'upsert': _upsert,
        'search': _search,
        'hybrid': _hybrid,
        'keyword': _keyword,
        'get': _get,
        'delete': _delete,
        'set_deleted': _set_deleted,
        'list': _list,
        'paths': _paths,
        'render': _render,
        'drop': _drop,
        'begin': _begin,
        'commit': _commit,
        'rollback': _rollback,
    }

    # ---- Searching ------------------------------------------------------------

    def _search_pg(
        self,
        cur: Any,
        collection: str,
        query: np.ndarray,
        metric: str,
        doc_filter: DocFilter,
        limit: Optional[int],
        retry_below: Optional[float],
        ef_search: Optional[int],
        with_embeddings: bool,
    ) -> List[Dict[str, Any]]:
        """
        ``PgVectorStoreBase.searchSemantic``: pgvector ranks, nearest first.

        A bounded search continues filtered HNSW scans (pgvector 0.8+); an unbounded one is exact. With
        ``retry_below``, a bounded search that finds fewer than ``limit`` rows scoring at or above it (or, after an
        iterative scan, none) is run again exactly, without the index, when the table has an ANN index. Rows with
        no distance, or scoring under ``MIN_SIMILARITY_SCORE``, are left out (``_convertToDocs``).
        """
        # Step 1: the scan's settings, for this transaction only
        where_sql, params = self._where(doc_filter)
        exact = limit is None
        iterative = not exact and self._iterative(cur)
        if iterative:
            cur.execute(PG_SQL['set_iterative_scan'])
        if ef_search is not None:
            cur.execute(PG_SQL['set_ef_search'], (int(ef_search),))

        def hit(record: Dict[str, Any]) -> Optional[Dict[str, Any]]:
            """A row as the reply keeps it, with its distance and score; None for one left out."""
            distance = record.pop('distance', None)
            if distance is None or not float(distance) < float('inf'):
                return None
            score = score_of(float(distance), metric)
            if score < MIN_SIMILARITY_SCORE:
                return None
            return dict(_row_out(record, with_embeddings), distance=float(distance), score=score)

        def run(key: str) -> List[Dict[str, Any]]:
            """Run one of the two search statements; an unbounded one reads one past the row cap."""
            statement = self._format(key, collection, similarity_operator=METRICS[metric], where_clause=where_sql)
            return self._rows(cur, statement, (_pg_vector(query), *params, MAX_ROWS + 1 if exact else limit), hit)

        # Step 2: the search, and its exact retry when the index found too few usable rows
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

    def _hybrid_pg(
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
        with_embeddings: bool,
        ranking: str = DEFAULT_HYBRID_RANKING,
    ) -> List[Dict[str, Any]]:
        """Ranked hybrid search in PostgreSQL: keyword matches and nearest rows, merged by rank."""
        where_sql, params = self._where(doc_filter)
        and_filter = ('AND ' + where_sql.split('WHERE ', 1)[1]) if where_sql else ''
        depth = min(MAX_ROWS, limit * HYBRID_DEPTH)
        if self._iterative(cur):
            cur.execute(PG_SQL['set_iterative_scan'])
        if ef_search is not None:
            cur.execute(PG_SQL['set_ef_search'], (int(ef_search),))
        statement = self._format(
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
            return dict(_row_out(record, with_embeddings), score=float(record['fused']), meaningScore=meaning, **ranks)

        values = (text, *params, depth, _pg_vector(query), *params, depth, limit)
        return self._rows(cur, statement, values, hit)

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

    def _search_sqlite(
        self,
        cur: Any,
        collection: str,
        query: np.ndarray,
        metric: str,
        doc_filter: DocFilter,
        limit: Optional[int],
        retry_below: Optional[float],
        ef_search: Optional[int],
        with_embeddings: bool,
    ) -> List[Dict[str, Any]]:
        """
        Rank the filtered rows in numpy, exactly, as pgvector's exact search would (C25).

        Refuses a collection above :data:`SQLITE_MAX_CHUNKS`. Keeps one distance per row, and reads the rest of only
        the rows it returns. A row whose distance is undefined (NaN: a zero vector under cosine) is left out. Every
        SQLite search is exact, so ``retry_below`` and ``ef_search`` change nothing.
        """
        # Step 1: the collection is small enough, and of the query's width
        cur.execute(self._format('count_documents', collection))
        total = int(cur.fetchone()[0])
        if total > SQLITE_MAX_CHUNKS:
            raise DoorRefusal(
                f'the collection {collection} holds {total} chunks; a SQLite vector store searches at most '
                f'{SQLITE_MAX_CHUNKS}. Set RR_DB_BROKER_URL and RR_DB_BROKER_TOKEN to use Postgres with pgvector'
            )
        dims = len(query)
        cur.execute(self._format('setup_record', collection), (CONTROL_OBJECT_ID,))
        setup = cur.fetchone()
        have_dims = int(setup[0] or 0) if setup else 0
        if have_dims and have_dims != dims:
            raise DoorQueryFailure(KIND_QUERY, f'different vector dimensions {have_dims} and {dims}')
        # Step 2: a distance for every filtered row whose embedding is of the query's width
        where_sql, params = self._where(doc_filter)
        width = dims * 4
        cur.execute(self._format('search_embeddings', collection, where_clause=where_sql), [width, *params])
        ids: List[np.ndarray] = []
        found: List[np.ndarray] = []
        while batch := cur.fetchmany(_SQLITE_BATCH):
            good = [(i, blob) for i, blob in batch if isinstance(blob, (bytes, memoryview)) and len(blob) == width]
            if good:
                matrix = np.frombuffer(b''.join(bytes(blob) for _, blob in good), dtype='<f4').reshape(len(good), dims)
                ids.append(np.fromiter((i for i, _ in good), dtype=np.int64, count=len(good)))
                found.append(distances(matrix, query, metric))
        if not ids:
            return []
        # Step 3: nearest first (ties by id), finite distances only, cut to the limit, then to the minimum score
        all_ids, all_distances = np.concatenate(ids), np.concatenate(found)
        finite = np.isfinite(all_distances)
        all_ids, all_distances = all_ids[finite], all_distances[finite]
        order = np.lexsort((all_ids, all_distances))[: (MAX_ROWS + 1 if limit is None else limit)]
        ranked = [(int(all_ids[i]), float(all_distances[i])) for i in order]
        ranked = [
            (row_id, d, score_of(d, metric)) for row_id, d in ranked if score_of(d, metric) >= MIN_SIMILARITY_SCORE
        ]
        if not ranked:
            return []
        # Step 4: the rows themselves, in rank order
        statement = self._format('rows_by_id', collection)
        rows = self._rows(cur, statement, (json.dumps([row_id for row_id, _, _ in ranked]),), lambda record: record)
        by_id = {row['id']: row for row in rows}
        return [
            dict(_row_out(by_id[row_id], with_embeddings), distance=distance, score=score)
            for row_id, distance, score in ranked
            if row_id in by_id
        ]

    # ---- Statements -----------------------------------------------------------

    def _format(self, key: str, collection: str, **parts: Any) -> str:
        """A statement with the validated collection's table and fixed parts put in."""
        return self._sql[key].format(collection=self._relation(collection), **parts)

    def _relation(self, collection: str) -> str:
        """The validated collection's table as this dialect's statements name it."""
        return pg_relation(collection) if self._postgres else collection

    def _rows(self, cur: Any, statement: str, params: Any, convert: Callable[[Dict[str, Any]], Any]) -> List[Any]:
        """Run a statement and keep what ``convert`` makes of each row (``{column: value}``); None leaves it out."""
        cur.execute(statement, params)
        names = [column[0] for column in cur.description or ()]
        kept = (convert(dict(zip(names, row))) for row in cur.fetchall())
        return [item for item in kept if item is not None]

    def _array(self, values: Sequence[Any]) -> Any:
        """A list as ``= ANY`` binds it: a list on Postgres, one JSON array on SQLite."""
        return list(values) if self._postgres else json.dumps(list(values))

    def _any_of(self, column: str) -> str:
        """``column`` is one of a bound list."""
        if self._postgres:
            return f'{column} = ANY(%s)'
        return f'{column} IN (SELECT value FROM json_each(?))'

    def _page(self, params: List[Any], offset: int, limit: int) -> List[Any]:
        """The page values of ``get_paths`` and ``list_documents``: Postgres writes ``OFFSET ... LIMIT``."""
        return [*params, offset, limit] if self._postgres else [*params, limit, offset]

    def _where(self, doc_filter: DocFilter) -> Tuple[str, List[Any]]:
        """
        A ``DocFilter`` as ``('WHERE ...', values)``, or ``('', [])`` (``rocketride_vector``'s ``_convertFilter``).

        ``isDeleted`` None or False reads live rows only; True reads both.
        """
        ph = self._ph
        clauses: List[str] = []
        params: List[Any] = []
        for column, value, many in (
            ('nodeId', doc_filter.nodeId, False),
            ('isTable', doc_filter.isTable, False),
            ('tableId', doc_filter.tableIds, True),
            ('parent', doc_filter.parent, False),
            ('parent', doc_filter.parents, True),
            ('permissionId', doc_filter.permissions, True),
            ('objectId', doc_filter.objectIds, True),
        ):
            if value is not None:
                clauses.append(self._any_of(column) if many else f'{column} = {ph}')
                params.append(self._array(value) if many else value)
        if not doc_filter.isDeleted:
            clauses.append(f'isDeleted = {ph}')
            params.append(False)
        if doc_filter.chunkIds is not None:
            clauses.append(self._any_of('chunkId'))
            params.append(self._array(doc_filter.chunkIds))
        if doc_filter.minChunkId is not None:
            clauses.append(f'chunkId >= {ph}')
            params.append(doc_filter.minChunkId)
        if doc_filter.maxChunkId is not None:
            clauses.append(f'chunkId <= {ph}')
            params.append(doc_filter.maxChunkId)
        if not clauses:
            return '', []
        return 'WHERE ' + ' AND '.join(clauses), params

    def _exists(self, cur: Any, collection: str) -> bool:
        """Whether the collection's table exists (an unquoted name folds to lower case)."""
        cur.execute(self._sql['check_collection_exists'], (collection.lower(),))
        return bool(cur.fetchone()[0])

    def _control(self, cur: Any, collection: str) -> Tuple[int, str]:
        """A write's view of the setup record: its vector size and model; anything but exactly one is refused."""
        cur.execute(self._format('control_row', collection), (CONTROL_OBJECT_ID,))
        rows = cur.fetchall()
        if len(rows) != 1:
            found = 'more than one' if len(rows) > 1 else '0'
            raise DoorRefusal(
                f'Collection setup record is missing or invalid (found {found}, expected 1). '
                'Choose a new collection or table name.'
            )
        dims, model = rows[0]
        return int(dims or 0), model or ''

    def _check_shape(self, cur: Any, collection: str, doing: str) -> None:
        """Refuse a table that lacks a column a collection has: the database door's own tables share the database."""
        cur.execute(self._sql['collection_columns'], (self._relation(collection),))
        have = {str(row[0]).lower() for row in cur.fetchall()}
        missing = [name for name in COLLECTION_COLUMNS if name.lower() not in have]
        if missing:
            raise DoorRefusal(
                f'the table {collection} is not a vector collection (it has no {", ".join(missing)} '
                f'column{"s" if len(missing) > 1 else ""}), so the vector door will not {doing} it; '
                'a table of your own is reached through the database door'
            )

    def _insert(self, cur: Any, collection: str, rows: Sequence[Dict[str, Any]]) -> None:
        """Insert rows of :data:`CHUNK_COLUMNS`, one statement each (``addChunks``)."""
        statement = self._format(
            'insert_chunk',
            collection,
            columns=', '.join(CHUNK_COLUMNS),
            placeholders=', '.join([self._ph] * len(CHUNK_COLUMNS)),
        )
        for row in rows:
            vector = row['embedding']
            embedding = _pg_vector(vector) if self._postgres else np.asarray(vector, dtype='<f4').tobytes()
            cur.execute(statement, [*(row[column] for column in CHUNK_COLUMNS[:-1]), embedding])

    def _has_keywords(self, cur: Any, collection: str) -> bool:
        """Whether the collection has the keyword column a collection made with ``keywords`` has."""
        cur.execute(self._sql['collection_columns'], (self._relation(collection),))
        return any(str(row[0]).lower() == KEYWORDS_COLUMN for row in cur.fetchall())

    def _create(
        self, cur: Any, collection: str, dims: int, metric: str, m: int, ef_construction: int, keywords: bool
    ) -> None:
        """The table, and what records its metric: the HNSW index (unless too wide), or SQLite's metadata table."""
        if not self._postgres:
            if keywords:
                raise DoorRefusal(KEYWORDS_NEED_POSTGRES)
            cur.execute(self._format('create_collection', collection))
            cur.execute(SQLITE_SQL['create_meta'])
            cur.execute(SQLITE_SQL['set_metric'], (collection.lower(), metric))
            return
        cur.execute(self._format('create_collection', collection, vector_size=int(dims)))
        if keywords:
            cur.execute(self._format('add_keywords', collection))
            cur.execute(self._format('create_keywords_index', collection))
        if dims <= HNSW_MAX_DIMS:
            parts = {'index_name': hnsw_index_name(collection), 'opclass': OPCLASSES[metric], 'm': int(m)}
            cur.execute(self._format('create_hnsw_index', collection, ef_construction=int(ef_construction), **parts))

    def _recorded_metric(self, cur: Any, collection: str) -> Optional[str]:
        """The metric the collection records: its HNSW index's operator class, or SQLite's metadata table; or None."""
        if self._postgres:
            cur.execute(PG_SQL['collection_metric'], (pg_relation(collection),))
            row = cur.fetchone()
            return next((metric for metric, opclass in OPCLASSES.items() if row and row[0] == opclass), None)
        cur.execute(SQLITE_SQL['meta_exists'])
        if not cur.fetchone()[0]:
            return None
        cur.execute(SQLITE_SQL['collection_metric'], (collection.lower(),))
        row = cur.fetchone()
        return row[0] if row and row[0] in METRICS else None

    # ---- Transactions -----------------------------------------------------------

    @contextmanager
    def _unit(self, write: bool) -> Iterator[Any]:
        """
        A cursor for one operation, in a transaction of its own, or in a savepoint of the handle's transaction.

        Committed (or the savepoint released) when the block ends, rolled back when it raises. Every statement in
        it is bounded by :data:`OPERATION_SECONDS`.
        """
        # Step 1: an aborted handle transaction takes nothing more but its rollback (or its commit, refused)
        if self._outer and self._aborted:
            raise DoorQueryFailure(KIND_ABORTED, TRANSACTION_ABORTED)
        outer = self._outer
        conn = self._connection()
        cur = conn.cursor()
        try:
            # Step 2: the time limit (SET LOCAL lasts to the transaction's end), then the savepoint or the transaction
            if self._postgres:
                cur.execute(f'SET LOCAL statement_timeout = {int(OPERATION_SECONDS * 1000)}')
            else:
                self._deadline = time.monotonic() + OPERATION_SECONDS
            if outer:
                cur.execute(f'SAVEPOINT {_OP_SAVEPOINT}')
            elif not self._postgres:
                cur.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield cur
            # Step 3: the work stands
            if outer:
                cur.execute(f'RELEASE SAVEPOINT {_OP_SAVEPOINT}')
            elif self._postgres:
                conn.commit()
            else:
                cur.execute('COMMIT')
        except Exception as exc:
            told = self._failed(cur, exc, outer)
            if told is exc:
                raise
            raise told from None
        finally:
            self._deadline = None
            try:
                cur.close()
            except Exception:  # noqa: BLE001 - the cursor of a closed connection is gone either way
                pass

    def _failed(self, cur: Any, exc: Exception, outer: bool) -> Exception:
        """
        Undo a failed operation and say how it failed: the exception to raise.

        Outside the handle's transaction the operation's own is rolled back. Inside it, the door's own refusal
        undoes that operation alone (its savepoint); a database failure or a timeout leaves the transaction aborted
        (Postgres does; SQLite rolls it back now, so it holds no lock); a lost connection ends it.
        """
        # Step 1: the rollback must never meet the deadline
        self._deadline = None
        lost = self._is_lost(exc)
        database = self._is_database(exc)
        timed_out = database and self._is_timeout(exc)
        # Step 2: inside the handle's transaction
        if outer:
            if lost:
                self._drop_connection()
                return DoorQueryFailure(KIND_LOST, LOST)
            if not database:
                # The door's own refusal or argument: only this operation is undone
                try:
                    cur.execute(f'ROLLBACK TO SAVEPOINT {_OP_SAVEPOINT}')
                    cur.execute(f'RELEASE SAVEPOINT {_OP_SAVEPOINT}')
                except Exception:  # noqa: BLE001 - a savepoint that cannot be rolled back leaves the transaction unknown
                    self._abort_outer()
                return ValueError(_NUMBER_TOO_LARGE) if isinstance(exc, OverflowError) else exc
            self._abort_outer()
            if timed_out:
                return DoorQueryFailure(KIND_ABORTED, f'{_timed_out()}; {TRANSACTION_ABORTED_NOW}')
            return DoorQueryFailure(KIND_QUERY, f'{self._message(exc)}; {TRANSACTION_ABORTED_NOW}')
        # Step 3: outside it, the operation's own transaction is rolled back; a broken connection is dropped
        self._rollback_quietly()
        if lost:
            self._drop_connection()
        if isinstance(exc, OverflowError):
            # A number SQLite cannot hold (a filter's whole number past 64 bits) is the caller's argument
            return ValueError(_NUMBER_TOO_LARGE)
        if not database:
            return exc
        return (
            DoorQueryFailure(KIND_TIMEOUT, _timed_out())
            if timed_out
            else DoorQueryFailure(KIND_QUERY, self._message(exc))
        )

    def _is_database(self, exc: BaseException) -> bool:
        """Whether a failure is the driver's (the database's), as against the door's own."""
        return isinstance(exc, _psycopg2().Error if self._postgres else sqlite3.Error)

    def _is_timeout(self, exc: BaseException) -> bool:
        """Whether a statement was stopped: past its time limit, or cancelled (``cancel``)."""
        if self._postgres:
            return isinstance(exc, _psycopg2().extensions.QueryCanceledError)
        return 'interrupted' in str(exc).lower()

    def _is_lost(self, exc: BaseException) -> bool:
        """Whether a failure means the connection is gone (a cancelled statement leaves it usable)."""
        if not self._postgres:
            return isinstance(exc, sqlite3.ProgrammingError)
        psycopg2 = _psycopg2()
        closed = bool(getattr(self._conn, 'closed', 0))
        if isinstance(exc, psycopg2.extensions.QueryCanceledError):
            return closed
        return isinstance(exc, (psycopg2.OperationalError, psycopg2.InterfaceError)) or closed

    def _message(self, exc: Exception) -> str:
        """The database's own words for a failure: never the statement or the connection's details."""
        return _pg_message(exc) if self._postgres else _sqlite_words(exc)

    def _abort_outer(self) -> None:
        """Mark the handle's transaction aborted; SQLite's is rolled back now, so it holds no lock."""
        self._aborted = True
        if not self._postgres:
            self._rollback_quietly()

    def _rollback_outer(self) -> None:
        """Roll back the handle's own transaction and forget it."""
        self._rollback_quietly()
        self._outer = self._aborted = False

    def _rollback_quietly(self) -> None:
        """Roll back whatever transaction the connection holds; a connection that cannot is dropped."""
        conn = self._conn
        if conn is None:
            return
        try:
            if self._postgres:
                conn.rollback()
            elif conn.in_transaction:
                conn.execute('ROLLBACK')
        except Exception:  # noqa: BLE001 - a connection that cannot roll back is dropped
            self._drop_connection()

    # ---- Connecting -------------------------------------------------------------

    def _connection(self) -> Any:
        """The open connection, connecting first when there is none."""
        if self._conn is None:
            self._conn = self._connect_pg() if self._postgres else self._connect_sqlite()
        return self._conn

    def _drop_connection(self) -> None:
        """Close and forget the connection, which ends the handle's transaction; never raises."""
        conn, self._conn = self._conn, None
        self._outer = self._aborted = False
        self._iterative_scan = None
        if conn is not None:
            try:
                conn.close()
            except Exception as exc:  # noqa: BLE001 - the handle ends whatever its connection does
                _log.debug('vector door: close failed (%s)', type(exc).__name__)

    def _connect_pg(self) -> Any:
        """
        Connect to the target with psycopg2, the hosted server's TLS rule added (``backend.pg_connect_args``).

        A failure is :data:`PG_CONNECT_FAILED`, never the driver's text (it names the host).
        """
        psycopg2 = _psycopg2()
        try:
            host = make_url(self._url).host or ''
            conn = psycopg2.connect(
                _libpq_dsn(self._url),
                connect_timeout=CONNECT_SECONDS,
                client_encoding='UTF8',
                **pg_connect_args(host),
            )
        except Exception as exc:
            _log.warning('vector door: cannot connect to target %s (%s)', self._key, type(exc).__name__)
            raise DoorConnectFailure(PG_CONNECT_FAILED) from None
        conn.autocommit = False
        return conn

    def _connect_sqlite(self) -> Any:
        """
        Open the owner's SQLite file with the OSS pragmas, confined to that file and stopped at its deadline.

        ``sqlite_guard`` denies ``ATTACH``, ``DETACH`` and every pragma off its list.
        """
        try:
            path = make_url(self._url).database or ':memory:'
        except Exception:  # noqa: BLE001 - a URL that does not parse names no file
            raise DoorQueryFailure(KIND_QUERY, 'the vector database URL is not a SQLite URL') from None
        conn = None
        try:
            # Step 1: open the file; any worker thread may use the connection, one at a time
            conn = sqlite3.connect(path, timeout=5.0, isolation_level=None, check_same_thread=False)
            # Step 2: the pragmas, the guard and the deadline
            for pragma in SQLITE_PRAGMAS:
                conn.execute(pragma)
            sqlite_guard.guard(conn)
            conn.set_progress_handler(
                lambda: int(self._deadline is not None and time.monotonic() > self._deadline), SQLITE_PROGRESS_STEPS
            )
        except sqlite3.Error as exc:
            if conn is not None:
                conn.close()
            raise DoorConnectFailure(f'{SQLITE_OPEN_FAILED}: {_sqlite_words(exc)}') from None
        return conn


__all__ = [
    'ABORTED_COMMIT',
    'CHUNK_COLUMNS',
    'DEFAULT_HNSW_EF_CONSTRUCTION',
    'DEFAULT_HNSW_M',
    'EF_SEARCH_RANGE',
    'HNSW_MAX_DIMS',
    'LOST',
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
    'SQLITE_MAX_CHUNKS',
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
