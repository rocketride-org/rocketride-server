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
Tests for ai.doors.vector: the vector door's backend (R7).

The SQLite backend runs for real on a file under ``tmp_path``. The Postgres
one runs against a live PostgreSQL with pgvector (``RR_TEST_PG_DSN``) and is
skipped without it; its statements are checked against ``pgvector_store.py``'s
SEARCH_SQL, and its table layout against store_postgres's in
``nodes/test/store_postgres/test_table_layout.py``. The SQL cases of the nodes' live suites
(``test_vector_store_writes_live.py``, ``test_vector_store_listing_live.py``,
``test_pgvector_search_live.py``), which no longer run against
rocketride_vector, are here: their behaviour on both backends.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import sqlite3
import threading
import time
from pathlib import Path
from uuid import uuid4

import numpy as np
import psycopg2
import psycopg2.errors
import pytest

from ai.common.schema import DocFilter
from ai.common.store.pgvector_store import SEARCH_SQL
from ai.doors import vector
from ai.doors.backend import (
    KIND_OVERFLOW,
    KIND_QUERY,
    KIND_TIMEOUT,
    KIND_ABORTED,
    KIND_ABORTED_COMMIT,
    KIND_LOST,
    KIND_NO_TRANSACTION,
    MAX_REPLY_BYTES,
    MAX_ROWS,
    DoorConnectFailure,
    DoorQueryFailure,
    DoorRefusal,
    Target,
)
from ai.doors.vector import PG_SQL, VectorBackend, decode_embedding, encode_embedding, pg_relation

PG_URL = 'postgresql+psycopg2://tenant:s3cret-pw@pooler.internal:6432/tenant_db?sslmode=require'

#: A returned row's keys: the whole stored row but its embedding, which comes only with withEmbeddings
ROW_FIELDS = {
    'objectId',
    'chunkId',
    'content',
    'parent',
    'nodeId',
    'permissionId',
    'isTable',
    'tableId',
    'id',
    'isDeleted',
    'modelName',
    'vectorSize',
}
WIRE_FIELDS = ROW_FIELDS | {'embedding'}

# ==== Helpers ================================================================


def _sqlite_target(path: Path) -> Target:
    return Target(
        key=str(path),
        kind='user',
        owner_id='local',
        org_id='local',
        dialect='sqlite',
        url=f'sqlite:///{path.as_posix()}',
    )


def _chunk(object_id, chunk_id, embedding, **fields):
    chunk = {
        'objectId': object_id,
        'chunkId': chunk_id,
        'embedding': encode_embedding(embedding),
        'content': fields.pop('content', f'{object_id}:{chunk_id}'),
    }
    chunk.update(fields)
    return chunk


def _filter(**fields):
    """A filter as the node sends it: ``DocFilter.model_dump(mode='json')``, None values kept."""
    return DocFilter(**fields).model_dump(mode='json')


def _call(backend, op, **args):
    body, data = backend.call(op, args, None)
    assert data is None
    return body


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / 'user-local.sqlite'


@pytest.fixture
def lite(db_path):
    backend = VectorBackend(_sqlite_target(db_path))
    yield backend
    backend.close()


def _raw(db_path):
    return sqlite3.connect(str(db_path))


def _ids(rows):
    return [(row['objectId'], row['chunkId']) for row in rows]


# ==== Embeddings on the wire =================================================


def test_embedding_round_trips_as_little_endian_float32():
    values = [0.1, -2.5, 3.0e-7, 1.0e30, 0.0]
    wire = encode_embedding(values)
    assert base64.b64decode(wire) == np.asarray(values, dtype='<f4').tobytes()
    decoded = decode_embedding(wire)
    assert decoded.dtype == np.dtype('<f4')
    assert decoded.tolist() == np.asarray(values, dtype=np.float32).tolist()
    assert decode_embedding(encode_embedding(np.asarray(values))).tolist() == decoded.tolist()


@pytest.mark.parametrize(
    'value',
    [
        None,
        [1.0, 2.0],
        'not base64!',
        base64.b64encode(b'abc').decode(),
        '',
        encode_embedding([1.0, float('nan')]),
        encode_embedding([float('inf')]),
    ],
)
def test_embedding_decode_refuses_what_is_not_a_float32_vector(value):
    with pytest.raises(ValueError):
        decode_embedding(value)


def test_stored_blob_is_the_wire_bytes_and_comes_back(lite, db_path):
    _call(lite, 'ensure', collection='docs', dims=3)
    wire = encode_embedding([1.5, -2.0, 0.25])
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1.5, -2.0, 0.25])])
    with _raw(db_path) as raw:
        (blob,) = raw.execute("SELECT embedding FROM docs WHERE objectId = 'a'").fetchone()
    assert blob == np.asarray([1.5, -2.0, 0.25], dtype='<f4').tobytes()
    (row,) = _call(lite, 'get', collection='docs', filter=_filter(objectIds=['a']), withEmbeddings=True)['rows']
    assert row['embedding'] == wire


def test_a_pgvector_text_embedding_comes_back_as_base64():
    assert vector._embedding_out('[1,-2.5,0.25]') == encode_embedding([1, -2.5, 0.25])
    assert vector._embedding_out(None) is None
    assert vector._embedding_out([0.5, 1]) == encode_embedding([0.5, 1])


# ==== Collection names =======================================================


#: A trailing newline (``match`` with ``$`` passes it, ``fullmatch`` does not) and non-ASCII letters
#: (``\w``-style or Unicode-aware rules pass them) are each refused
BAD_NAMES = [
    '',
    '1docs',
    'a-b',
    'a b',
    'x' * 64,
    'docs;drop table x',
    'a"b',
    'docs.x',
    ' docs',
    None,
    7,
    'docs\n',
    'dócs',
    'док',
    'docs٣',
]
OPS = [
    'ensure',
    'info',
    'upsert',
    'search',
    'keyword',
    'get',
    'delete',
    'set_deleted',
    'list',
    'paths',
    'render',
    'drop',
]


@pytest.mark.parametrize('name', BAD_NAMES)
@pytest.mark.parametrize('op', OPS)
def test_every_op_refuses_an_invalid_collection_name(lite, name, op):
    args = {
        'collection': name,
        'dims': 2,
        'chunks': [],
        'embedding': encode_embedding([1, 0]),
        'text': 'x',
        'objectIds': [],
        'deleted': True,
        'objectId': 'a',
    }
    with pytest.raises(ValueError, match='Invalid collection name'):
        lite.call(op, args, None)


@pytest.mark.parametrize('name', ['docs', '_d', 'A_b9', 'x' * 63])
def test_valid_collection_names(lite, name):
    assert _call(lite, 'ensure', collection=name, dims=2)['created'] is True


def test_a_mixed_case_name_is_one_table(lite):
    _call(lite, 'ensure', collection='MyDocs', dims=2)
    assert _call(lite, 'info', collection='mydocs')['exists'] is True
    assert _call(lite, 'ensure', collection='MYDOCS', dims=2)['created'] is False


# ==== ensure and info ========================================================


def test_ensure_creates_the_layout_and_the_setup_record(lite, db_path):
    reply = _call(
        lite,
        'ensure',
        collection='docs',
        dims=3,
        metric='l2',
        model='text-embed-3',
        index={'m': 8, 'efConstruction': 40},
    )
    assert reply == {'created': True, 'dims': 3, 'metric': 'l2', 'model': 'text-embed-3'}
    with _raw(db_path) as raw:
        columns = [row[1] for row in raw.execute('PRAGMA table_info(docs)')]
        control = raw.execute(
            'SELECT objectId, chunkId, isDeleted, vectorSize, modelName, content, embedding FROM docs'
        ).fetchall()
        metric = raw.execute('SELECT metric FROM "rocketride.vector" WHERE collection = ?', ('docs',)).fetchone()
    assert columns == ['id'] + list(vector.CHUNK_COLUMNS)
    assert control == [('schema', 0, 1, 3, 'text-embed-3', '', np.zeros(3, dtype='<f4').tobytes())]
    assert metric == ('l2',)


@pytest.mark.parametrize('word,canonical', [('cosine', 'cosine'), ('l2', 'l2'), ('inner_product', 'ip'), ('ip', 'ip')])
def test_ensure_takes_rocketride_vectors_metric_words(lite, word, canonical):
    assert _call(lite, 'ensure', collection='docs', dims=2, metric=word)['metric'] == canonical


def test_ensure_of_an_existing_collection_reports_it(lite):
    _call(lite, 'ensure', collection='docs', dims=3, metric='inner_product', model='m1')
    reply = _call(lite, 'ensure', collection='docs', dims=3, metric='cosine', model='m1')
    assert reply == {'created': False, 'dims': 3, 'metric': 'ip', 'model': 'm1'}


def test_ensure_refuses_other_dims(lite):
    _call(lite, 'ensure', collection='docs', dims=3, model='m1')
    with pytest.raises(DoorRefusal, match='3 dimensions, not 4'):
        _call(lite, 'ensure', collection='docs', dims=4, model='m1')


def test_ensure_refuses_another_model(lite):
    _call(lite, 'ensure', collection='docs', dims=3, model='m1')
    with pytest.raises(DoorRefusal, match="embedded with 'm1', not 'm2'"):
        _call(lite, 'ensure', collection='docs', dims=3, model='m2')


@pytest.mark.parametrize(
    'args',
    [
        {'dims': None},
        {'dims': 0},
        {'dims': vector.MAX_DIMS + 1},
        {'dims': 2, 'metric': 'manhattan'},
        {'dims': 2, 'index': {'m': 1}},
        {'dims': 2, 'index': {'efConstruction': 2000}},
        {'dims': 2, 'index': 'hnsw'},
        {'dims': True},
    ],
)
def test_ensure_checks_its_arguments(lite, args):
    with pytest.raises(ValueError):
        _call(lite, 'ensure', collection='docs', **args)


def test_ensure_refuses_a_table_without_a_setup_record_but_info_reads_it_as_the_nodes_pg_tables_check_did(
    lite, db_path
):
    with _raw(db_path) as raw:
        raw.execute('CREATE TABLE docs (id INTEGER PRIMARY KEY, objectId TEXT, vectorSize INTEGER, modelName TEXT)')
    with pytest.raises(DoorRefusal, match='setup record is missing'):
        _call(lite, 'ensure', collection='docs', dims=2)
    # A read never refuses for the setup records: rocketride_vector's reads asked pg_tables only
    assert _call(lite, 'info', collection='docs') == {
        'exists': True,
        'dims': 0,
        'model': '',
        'metric': None,
        'setupRows': 0,
    }


def test_a_table_not_shaped_like_a_collection_is_neither_dropped_nor_counted(lite, db_path):
    # Failing first: drop ran DROP TABLE on any table of the scope's database, and info count counted it. A table the
    # database door made is refused, in words, and stays
    with _raw(db_path) as raw:
        raw.execute('CREATE TABLE orders (id INTEGER PRIMARY KEY, total REAL)')
        raw.execute('INSERT INTO orders (total) VALUES (1.5)')
    with pytest.raises(DoorRefusal, match=r'the table orders is not a vector collection .*will not drop it'):
        _call(lite, 'drop', collection='orders')
    with pytest.raises(DoorRefusal, match=r'the table orders is not a vector collection .*will not count it'):
        _call(lite, 'info', collection='orders', count=True)
    with _raw(db_path) as raw:
        assert raw.execute('SELECT COUNT(*) FROM orders').fetchone()[0] == 1
    # Dropping a table that is not there is still nothing
    assert _call(lite, 'drop', collection='nothing_here') == {}


def test_a_broken_collection_with_a_collections_columns_still_drops_and_counts(lite, db_path):
    # The pair: a collection whose setup record is gone has the columns, and drops as rocketride_vector dropped it
    _call(lite, 'ensure', collection='docs', dims=2, model='m')
    with _raw(db_path) as raw:
        raw.execute('DELETE FROM docs')
    assert _call(lite, 'info', collection='docs', count=True)['count'] == 0
    assert _call(lite, 'drop', collection='docs') == {}
    assert _call(lite, 'info', collection='docs')['exists'] is False


def test_info_counts_every_row(lite):
    assert _call(lite, 'info', collection='docs', count=True) == {
        'exists': False,
        'dims': 0,
        'model': '',
        'count': 0,
        'metric': None,
        'setupRows': 0,
    }
    _call(lite, 'ensure', collection='docs', dims=2, model='test-model', metric='inner_product')
    _call(
        lite,
        'upsert',
        collection='docs',
        chunks=[_chunk('a', 0, [1, 0]), _chunk('b', 0, [1, 0]), _chunk('b', 1, [0, 1]), _chunk('c', 0, [0, 1])],
    )
    _call(lite, 'set_deleted', collection='docs', objectIds=['b'], deleted=True)
    # listing stats: four chunks and the control row, soft-deleted ones included (COUNT(*))
    assert _call(lite, 'info', collection='docs', count=True) == {
        'exists': True,
        'dims': 2,
        'model': 'test-model',
        'count': 5,
        'metric': 'ip',
        'setupRows': 1,
    }


def test_info_without_count_counts_nothing_as_the_nodes_pg_tables_check_did(lite, db_path):
    # rocketride_vector's existence check was one pg_tables lookup: info counts the table only when asked
    _call(lite, 'ensure', collection='docs', dims=2, model='m1')
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0])])
    statements = []
    _trace(lite, statements)
    body = _call(lite, 'info', collection='docs')
    assert body == {'exists': True, 'dims': 2, 'model': 'm1', 'metric': 'cosine', 'setupRows': 1}
    assert 'count' not in body
    assert not any(s.startswith('SELECT COUNT(*) FROM') for s in statements)
    assert _call(lite, 'info', collection='never') == {
        'exists': False,
        'dims': 0,
        'model': '',
        'metric': None,
        'setupRows': 0,
    }


def _trace(backend, statements):
    """Record every statement the SQLite store's connection runs (sqlite3's trace callback)."""
    backend._connection().set_trace_callback(statements.append)


def _second_setup_record(db_path, collection='docs', dims=2, model='m1'):
    """A second setup record, as the old unlocked creation race (or a mixed-case second create) left one."""
    with _raw(db_path) as raw:
        raw.execute(
            f'INSERT INTO {collection} (content, objectId, isDeleted, chunkId, vectorSize, modelName) '
            "VALUES ('', 'schema', 1, 0, ?, ?)",
            (dims, model),
        )


def test_reads_tolerate_two_setup_records_as_the_nodes_pg_tables_reads_did(lite, db_path):
    # rocketride_vector's reads (searchKeyword, get, listDocuments, getPaths, render, remove, markDeleted, count)
    # asked pg_tables only; only createCollection's write path wanted exactly one setup record
    _call(lite, 'ensure', collection='docs', dims=2, model='m1')
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0], parent='/p')])
    _second_setup_record(db_path, dims=9, model='later')

    info = _call(lite, 'info', collection='docs', count=True)
    assert (info['dims'], info['model'], info['setupRows'], info['count']) == (2, 'm1', 2, 3)
    assert _ids(_call(lite, 'get', collection='docs')['rows']) == [('a', 0)]
    assert _ids(_call(lite, 'keyword', collection='docs', text='a')['rows']) == [('a', 0)]
    assert _ids(_call(lite, 'search', collection='docs', embedding=encode_embedding([1, 0]))['rows']) == [('a', 0)]
    assert _call(lite, 'list', collection='docs')['total'] == 1
    assert _call(lite, 'paths', collection='docs') == {'paths': {'/p': 'a'}}
    assert _call(lite, 'render', collection='docs', objectId='a')['text'] == 'a:0'
    assert _call(lite, 'set_deleted', collection='docs', objectIds=['a'], deleted=True) == {'updated': 1}
    assert _call(lite, 'delete', collection='docs', objectIds=['a']) == {'deleted': 1}

    # The writes keep their rule, as createCollection's did
    with pytest.raises(DoorRefusal, match='found more than one'):
        _call(lite, 'ensure', collection='docs', dims=2, model='m1')
    with pytest.raises(DoorRefusal, match='found more than one'):
        _call(lite, 'upsert', collection='docs', chunks=[_chunk('b', 0, [1, 0])])


def test_reads_tolerate_no_setup_record_as_the_nodes_pg_tables_reads_did(lite, db_path):
    _call(lite, 'ensure', collection='docs', dims=2, model='m1')
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0])])
    with _raw(db_path) as raw:
        raw.execute("DELETE FROM docs WHERE objectId = 'schema'")
    assert _call(lite, 'info', collection='docs')['setupRows'] == 0
    assert _ids(_call(lite, 'get', collection='docs')['rows']) == [('a', 0)]
    assert _ids(_call(lite, 'search', collection='docs', embedding=encode_embedding([1, 0]))['rows']) == [('a', 0)]


# ==== upsert (writes_live) ===================================================


def test_upsert_needs_the_collection(lite):
    with pytest.raises(DoorRefusal, match='ensure it first'):
        _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0])])


def test_an_empty_batch_creates_nothing(lite, db_path):
    assert _call(lite, 'upsert', collection='docs', chunks=[]) == {'written': 0}
    with _raw(db_path) as raw:
        assert raw.execute("SELECT COUNT(*) FROM sqlite_master WHERE name = 'docs'").fetchone() == (0,)


def test_upsert_writes_the_wire_fields_and_defaults(lite, db_path):
    _call(lite, 'ensure', collection='docs', dims=2)
    full = _chunk(
        'a', 0, [1, 0], content='hello', parent='/p/a.txt', nodeId='n1', permissionId=7, isTable=True, tableId=3
    )
    bare = _chunk('b', 0, [0, 1], content=None)
    # a key the table has no column for is not written (DocMetadata's signature and extras)
    full['signature'] = 'test-signature'
    full['extraField'] = 'ignored'
    assert _call(lite, 'upsert', collection='docs', chunks=[full, bare]) == {'written': 2}
    with _raw(db_path) as raw:
        rows = raw.execute(
            'SELECT content, objectId, nodeId, parent, permissionId, isDeleted, chunkId, isTable, tableId, '
            "vectorSize, modelName FROM docs WHERE objectId <> 'schema' ORDER BY objectId"
        ).fetchall()
    assert rows == [
        ('hello', 'a', 'n1', '/p/a.txt', 7, 0, 0, 1, 3, 2, ''),
        (None, 'b', None, None, None, 0, 0, None, None, 2, ''),
    ]


def test_replacement_preserves_other_documents(lite):
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(
        lite,
        'upsert',
        collection='docs',
        chunks=[_chunk('a', 0, [1, 0]), _chunk('a', 1, [1, 0]), _chunk('b', 0, [1, 0])],
    )
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0], content='replacement')])
    rows = _call(lite, 'get', collection='docs', filter=_filter(limit=None))['rows']
    assert [(r['objectId'], r['chunkId'], r['content']) for r in rows] == [('a', 0, 'replacement'), ('b', 0, 'b:0')]


def test_every_flush_of_one_object_is_kept(lite):
    """An object written in flushes of 64 chunks keeps all of them; only chunk 0 starts it over (#1986)."""
    _call(lite, 'ensure', collection='docs', dims=2)
    for flush in (range(0, 64), range(64, 128), range(128, 153)):
        _call(lite, 'upsert', collection='docs', chunks=[_chunk('big', i, [1, 0]) for i in flush])
    rows = _call(lite, 'get', collection='docs', filter=_filter(limit=None))['rows']
    assert [row['chunkId'] for row in rows] == list(range(153))
    _call(
        lite,
        'upsert',
        collection='docs',
        chunks=[_chunk('big', 0, [1, 0], content='again'), _chunk('big', 1, [1, 0], content='again')],
    )
    rows = _call(lite, 'get', collection='docs', filter=_filter(limit=None))['rows']
    assert [(r['chunkId'], r['content']) for r in rows] == [(0, 'again'), (1, 'again')]


def test_a_failed_batch_rolls_back_the_deletion_and_partial_inserts(lite):
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(
        lite,
        'upsert',
        collection='docs',
        chunks=[_chunk(o, 0, [1, 0], content=c) for o, c in (('a', 'original'), ('b', 'original'), ('c', 'untouched'))],
    )
    bad = _chunk('b', 0, [1, 0])
    bad['embedding'] = encode_embedding([float('nan'), 0.0])
    with pytest.raises(ValueError, match='not a finite number'):
        _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0], content='replacement'), bad])
    with pytest.raises(ValueError, match=r'chunks\[1\]\.chunkId'):
        _call(
            lite,
            'upsert',
            collection='docs',
            chunks=[_chunk('a', 0, [1, 0], content='replacement'), {**bad, 'chunkId': 'x'}],
        )

    def contents():
        return [(r['objectId'], r['content']) for r in _call(lite, 'get', collection='docs')['rows']]

    assert contents() == [('a', 'original'), ('b', 'original'), ('c', 'untouched')]
    # the handle still works
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0], content='recovered')])
    assert contents() == [('a', 'recovered'), ('b', 'original'), ('c', 'untouched')]


def test_upsert_refuses_another_vector_size(lite):
    _call(lite, 'ensure', collection='docs', dims=2)
    with pytest.raises(DoorRefusal, match='vector size of 2 but the document has 3'):
        _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0, 0])])


def test_upsert_refuses_another_model(lite):
    _call(lite, 'ensure', collection='docs', dims=2, model='m1')
    with pytest.raises(DoorRefusal, match='uses m1 but the document was encoded with m2'):
        _call(lite, 'upsert', collection='docs', model='m2', chunks=[_chunk('a', 0, [1, 0])])
    assert _call(lite, 'upsert', collection='docs', model='m1', chunks=[_chunk('a', 0, [1, 0])]) == {'written': 1}


@pytest.mark.parametrize(
    'chunk',
    [
        'a chunk',
        {'chunkId': 0, 'embedding': encode_embedding([1, 0])},
        {'objectId': 'a', 'embedding': encode_embedding([1, 0])},
        {'objectId': 'a', 'chunkId': 0},
        {'objectId': 'a', 'chunkId': 0, 'embedding': [1.0, 0.0]},
        {'objectId': 'a', 'chunkId': True, 'embedding': encode_embedding([1, 0])},
        {'objectId': 'a', 'chunkId': 0, 'embedding': encode_embedding([1, 0]), 'isTable': 'yes'},
        {'objectId': 'a', 'chunkId': 0, 'embedding': encode_embedding([1, 0]), 'permissionId': 1.5},
    ],
)
def test_upsert_checks_each_chunk(lite, chunk):
    _call(lite, 'ensure', collection='docs', dims=2)
    with pytest.raises(ValueError, match=r'chunks\[0\]'):
        _call(lite, 'upsert', collection='docs', chunks=[chunk])


def _sizes_and_models(lite):
    """Each stored chunk's objectId, vectorSize and modelName, read back through the door."""
    return [(r['objectId'], r['vectorSize'], r['modelName']) for r in _call(lite, 'get', collection='docs')['rows']]


def test_upsert_stores_a_chunks_matching_vector_size_and_model_or_the_defaults(lite):
    # A chunk that gives them stores them; one that does not stores the embedding's width and ''
    _call(lite, 'ensure', collection='docs', dims=2, model='m1')
    given = _chunk('a', 0, [1, 0], vectorSize=2, modelName='m1')
    assert _call(lite, 'upsert', collection='docs', chunks=[given, _chunk('b', 0, [0, 1])]) == {'written': 2}
    assert _sizes_and_models(lite) == [('a', 2, 'm1'), ('b', 2, '')]


def test_a_collection_without_a_model_stores_a_chunks_model_name_as_given(lite):
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0], modelName='m2')])
    assert _sizes_and_models(lite) == [('a', 2, 'm2')]


def test_upsert_refuses_a_vector_size_other_than_the_collections_and_writes_nothing(lite):
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0], content='original')])
    batch = [_chunk('a', 0, [1, 0], content='replacement'), _chunk('b', 0, [0, 1], vectorSize=5)]
    with pytest.raises(
        DoorRefusal, match=r"chunks\[1\]\.vectorSize is 5, but the collection's vectors have 2 dimensions"
    ):
        _call(lite, 'upsert', collection='docs', chunks=batch)
    assert [(r['objectId'], r['content']) for r in _call(lite, 'get', collection='docs')['rows']] == [('a', 'original')]


def test_upsert_refuses_a_model_name_other_than_the_collections_and_writes_nothing(lite):
    _call(lite, 'ensure', collection='docs', dims=2, model='m1')
    with pytest.raises(DoorRefusal, match=r"chunks\[0\]\.modelName is 'm2', but the collection was embedded with 'm1'"):
        _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0], modelName='m2')])
    assert _call(lite, 'get', collection='docs')['rows'] == []


def test_a_chunk_read_back_with_no_model_name_is_written_again(lite):
    # A chunk written without a model name is stored with '' and read back with it. Edited and written again as it was
    # read, its '' names no model, as one left out does: written, never refused as another model than the collection's
    _call(lite, 'ensure', collection='docs', dims=2, model='m1')
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0])])
    (row,) = _call(lite, 'get', collection='docs', withEmbeddings=True)['rows']
    assert row['modelName'] == ''
    assert _call(lite, 'upsert', collection='docs', chunks=[{**row, 'content': 'edited'}]) == {'written': 1}
    assert [(r['objectId'], r['content'], r['modelName']) for r in _call(lite, 'get', collection='docs')['rows']] == [
        ('a', 'edited', '')
    ]


def _setup_record(lite):
    """The collection's setup record as the door reads it, past the cache: info's facts and the stored row."""
    rows = _call(lite, 'get', collection='docs', filter=_filter(objectIds=['schema'], isDeleted=True))['rows']
    return _call(lite, 'info', collection='docs'), [
        (r['objectId'], r['chunkId'], r['isDeleted'], r['vectorSize'], r['modelName']) for r in rows
    ]


@pytest.mark.parametrize(
    'write',
    [
        lambda lite: _call(
            lite, 'upsert', collection='docs', chunks=[_chunk('schema', 0, [1, 0], vectorSize=5, modelName='x')]
        ),
        lambda lite: _call(lite, 'delete', collection='docs', objectIds=['a', 'schema']),
        lambda lite: _call(lite, 'set_deleted', collection='docs', objectIds=['schema'], deleted=False),
        lambda lite: _call(lite, 'set_deleted', collection='docs', objectIds=['a', 'schema'], deleted=True),
    ],
)
def test_a_document_cannot_write_remove_or_hide_the_setup_record(lite, write):
    _call(lite, 'ensure', collection='docs', dims=2, model='m1')
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0])])
    before = _setup_record(lite)
    assert before[1] == [('schema', 0, True, 2, 'm1')]
    with pytest.raises(ValueError, match="'schema' is reserved for the collection's setup record"):
        write(lite)
    assert _setup_record(lite) == before
    # Nothing else the call named changed, and the collection still takes writes
    assert [(r['objectId'], r['isDeleted']) for r in _call(lite, 'get', collection='docs')['rows']] == [('a', False)]
    assert _call(lite, 'upsert', collection='docs', chunks=[_chunk('b', 0, [0, 1])]) == {'written': 1}


# ==== search (SQLite) ========================================================


RANKING = {
    # metric: (query, {objectId: vector}, the order over MIN_SIMILARITY_SCORE, minScore, what minScore keeps)
    'cosine': ([1, 0], {'a': [1, 0], 'b': [1, 1], 'c': [0, 1], 'd': [-1, 0]}, ['a', 'b'], 0.8, ['a']),
    'l2': ([0, 0], {'a': [0, 0], 'b': [1, 0], 'c': [3, 0], 'd': [5, 0]}, ['a', 'b', 'c'], 0.4, ['a', 'b']),
    'inner_product': ([1, 0], {'a': [2, 0], 'b': [0.5, 0], 'c': [0.1, 0], 'd': [-1, 0]}, ['a', 'b'], 1.0, ['a']),
}


def _expected(metric, query, vec):
    """The distance pgvector gives and the score _convertToDocs gives."""
    q, v = np.asarray(query, dtype=np.float64), np.asarray(vec, dtype=np.float64)
    if metric == 'cosine':
        distance = 1 - float(q @ v / (np.linalg.norm(q) * np.linalg.norm(v)))
        return distance, 1 - distance
    if metric == 'l2':
        distance = float(np.linalg.norm(q - v))
        return distance, 1 / (1 + distance)
    distance = -float(q @ v)
    return distance, -distance


@pytest.mark.parametrize('metric', sorted(RANKING))
def test_search_ranks_and_scores_as_pgvector(lite, metric):
    query, vectors, order, min_score, kept = RANKING[metric]
    _call(lite, 'ensure', collection='docs', dims=2, metric=metric)
    _call(lite, 'upsert', collection='docs', chunks=[_chunk(oid, 0, vec) for oid, vec in vectors.items()])
    rows = _call(lite, 'search', collection='docs', embedding=encode_embedding(query), limit=10)['rows']
    # rows under MIN_SIMILARITY_SCORE (0.20) are dropped, as _convertToDocs dropped them
    assert [row['objectId'] for row in rows] == order
    for row in rows:
        distance, score = _expected(metric, query, vectors[row['objectId']])
        assert row['distance'] == pytest.approx(distance, abs=1e-6)
        assert row['score'] == pytest.approx(score, abs=1e-6)
        assert set(row) == ROW_FIELDS | {'distance', 'score'}
    rows = _call(lite, 'search', collection='docs', embedding=encode_embedding(query), minScore=min_score)['rows']
    assert [row['objectId'] for row in rows] == kept
    # a minScore under the floor keeps the floor
    rows = _call(lite, 'search', collection='docs', embedding=encode_embedding(query), minScore=-5)['rows']
    assert [row['objectId'] for row in rows] == order


def test_search_limit_takes_the_nearest(lite):
    _call(lite, 'ensure', collection='docs', dims=2, metric='l2')
    _call(lite, 'upsert', collection='docs', chunks=[_chunk(f'o{i}', 0, [i * 0.1, 0]) for i in range(10)])
    rows = _call(lite, 'search', collection='docs', embedding=encode_embedding([0.35, 0]), limit=3)['rows']
    assert [row['objectId'] for row in rows] == ['o3', 'o4', 'o2']
    assert _call(lite, 'search', collection='docs', embedding=encode_embedding([0, 0]), limit=0)['rows'] == []
    # a filter's limit applies when the argument is absent; its None is unbounded
    rows = _call(lite, 'search', collection='docs', embedding=encode_embedding([0, 0]), filter=_filter(limit=2))['rows']
    assert len(rows) == 2
    rows = _call(lite, 'search', collection='docs', embedding=encode_embedding([0, 0]), filter=_filter(limit=None))[
        'rows'
    ]
    assert len(rows) == 10


def test_search_metric_argument_wins_then_the_collection_record(lite, db_path):
    _call(lite, 'ensure', collection='docs', dims=2, metric='l2')
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 0, [3, 0])])
    other = VectorBackend(_sqlite_target(db_path))
    try:
        (row,) = _call(other, 'search', collection='docs', embedding=encode_embedding([0, 0]))['rows']
        assert row['score'] == pytest.approx(0.25)
        (row,) = _call(other, 'search', collection='docs', embedding=encode_embedding([1, 0]), metric='inner_product')[
            'rows'
        ]
        assert row['score'] == pytest.approx(3.0)
        (row,) = _call(other, 'search', collection='docs', embedding=encode_embedding([1, 0]), metric='cosine')['rows']
        assert row['score'] == pytest.approx(1.0)
    finally:
        other.close()


def test_search_omits_vectors_without_a_cosine_distance(lite):
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('undefined-distance', 0, [0, 0]), _chunk('a', 0, [1, 0])])
    rows = _call(lite, 'search', collection='docs', embedding=encode_embedding([1, 0]), filter=_filter(isDeleted=True))[
        'rows'
    ]
    # the setup record (deleted, zero vector) and the zero vector have no cosine distance
    assert [row['objectId'] for row in rows] == ['a']


SEARCH_FIXTURE = [
    _chunk('a', 0, [1, 0], parent='/x', nodeId='n1', permissionId=1, isTable=False, tableId=0),
    _chunk('a', 1, [1, 0.1], parent='/x', nodeId='n1', permissionId=1, isTable=True, tableId=5),
    _chunk('b', 0, [1, 0.2], parent='/y', nodeId='n2', permissionId=2, isTable=False, tableId=0),
    _chunk('c', 0, [1, 0.3], parent='/y', nodeId='n2', permissionId=3),
]


@pytest.mark.parametrize(
    'fields,expected',
    [
        ({}, [('a', 0), ('a', 1), ('b', 0)]),
        ({'isDeleted': False}, [('a', 0), ('a', 1), ('b', 0)]),
        ({'isDeleted': True}, [('a', 0), ('a', 1), ('b', 0), ('c', 0)]),
        ({'parent': '/y'}, [('b', 0)]),
        ({'nodeId': 'n1'}, [('a', 0), ('a', 1)]),
        ({'permissions': [2, 3]}, [('b', 0)]),
        ({'objectIds': ['a', 'c']}, [('a', 0), ('a', 1)]),
        ({'isTable': True, 'tableIds': [5]}, [('a', 1)]),
        ({'chunkIds': [1]}, [('a', 1)]),
        ({'minChunkId': 1}, [('a', 1)]),
        ({'maxChunkId': 0}, [('a', 0), ('b', 0)]),
    ],
)
def test_search_applies_the_filter(lite, fields, expected):
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(lite, 'upsert', collection='docs', chunks=SEARCH_FIXTURE)
    _call(lite, 'set_deleted', collection='docs', objectIds=['c'], deleted=True)
    rows = _call(lite, 'search', collection='docs', embedding=encode_embedding([1, 0]), filter=_filter(**fields))[
        'rows'
    ]
    assert sorted(_ids(rows)) == expected


def test_search_refuses_a_collection_over_the_sqlite_cap(lite, monkeypatch):
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0]), _chunk('b', 0, [0, 1])])
    monkeypatch.setattr(vector, 'SQLITE_MAX_CHUNKS', 3)
    assert len(_call(lite, 'search', collection='docs', embedding=encode_embedding([1, 0]))['rows']) == 1
    monkeypatch.setattr(vector, 'SQLITE_MAX_CHUNKS', 2)
    with pytest.raises(DoorRefusal, match='holds 3 chunks; a SQLite vector store searches at most 2'):
        _call(lite, 'search', collection='docs', embedding=encode_embedding([1, 0]))


def test_search_refuses_other_dimensions(lite):
    _call(lite, 'ensure', collection='docs', dims=2)
    with pytest.raises(DoorQueryFailure, match='different vector dimensions 2 and 3') as failure:
        _call(lite, 'search', collection='docs', embedding=encode_embedding([1, 0, 0]))
    assert failure.value.kind == KIND_QUERY
    # the handle still works
    assert _call(lite, 'search', collection='docs', embedding=encode_embedding([1, 0])) == {'rows': []}


def test_search_of_a_missing_collection_is_empty(lite):
    assert _call(lite, 'search', collection='docs', embedding=encode_embedding([1, 0])) == {'rows': []}


@pytest.mark.parametrize(
    'args',
    [
        {'efSearch': 0},
        {'efSearch': 1001},
        {'minScore': 'high'},
        {'minScore': float('nan')},
        {'exactRetryBelow': 'low'},
        {'exactRetryBelow': True},
        {'metric': 'dot'},
        {'filter': 'x'},
        {'filter': {'limit': 'many'}},
        {'filter': {'objectIds': 'a'}},
    ],
)
def test_search_checks_its_arguments(lite, args):
    _call(lite, 'ensure', collection='docs', dims=2)
    with pytest.raises(ValueError):
        _call(lite, 'search', collection='docs', embedding=encode_embedding([1, 0]), **args)


# ==== keyword, get ===========================================================


def test_keyword_matches_a_case_sensitive_substring(lite):
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(
        lite,
        'upsert',
        collection='docs',
        chunks=[
            _chunk('a', 0, [1, 0], content='The Quick fox', parent='/x'),
            _chunk('b', 0, [1, 0], content='the quick dog', parent='/y'),
            _chunk('c', 0, [1, 0], content='quick, gone'),
        ],
    )
    _call(lite, 'set_deleted', collection='docs', objectIds=['c'], deleted=True)
    rows = _call(lite, 'keyword', collection='docs', text='quick')['rows']
    assert sorted(row['objectId'] for row in rows) == ['b']
    assert set(rows[0]) == ROW_FIELDS
    rows = _call(lite, 'keyword', collection='docs', text='Quick', filter=_filter(parent='/x'))['rows']
    assert [row['objectId'] for row in rows] == ['a']
    rows = _call(lite, 'keyword', collection='docs', text='quick', filter=_filter(isDeleted=True))['rows']
    assert sorted(row['objectId'] for row in rows) == ['b', 'c']
    assert len(_call(lite, 'keyword', collection='docs', text='', limit=1)['rows']) == 1
    assert len(_call(lite, 'keyword', collection='docs', text='', limit=None)['rows']) == 2


def test_get_returns_whole_rows_in_order(lite):
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(
        lite,
        'upsert',
        collection='docs',
        chunks=[
            _chunk('b', 1, [1, 0]),
            _chunk('b', 0, [1, 0]),
            _chunk('a', 0, [0, 1], parent='/p', isTable=True, tableId=2),
        ],
    )
    rows = _call(lite, 'get', collection='docs')['rows']
    assert _ids(rows) == [('a', 0), ('b', 0), ('b', 1)]
    first = rows[0]
    assert set(first) == ROW_FIELDS
    assert first == {
        'id': first['id'],
        'objectId': 'a',
        'chunkId': 0,
        'content': 'a:0',
        'parent': '/p',
        'nodeId': None,
        'permissionId': None,
        'isDeleted': False,
        'isTable': True,
        'tableId': 2,
        'vectorSize': 2,
        'modelName': '',
    }
    # the embedding comes when asked for
    (whole,) = _call(lite, 'get', collection='docs', limit=1, withEmbeddings=True)['rows']
    assert whole == dict(first, embedding=encode_embedding([0, 1]))
    assert rows[1]['isTable'] is None
    page = _call(lite, 'get', collection='docs', limit=1, offset=1)['rows']
    assert _ids(page) == [('b', 0)]
    # the filter's own limit and offset apply when the arguments are absent
    assert _ids(_call(lite, 'get', collection='docs', filter=_filter(limit=1, offset=2))['rows']) == [('b', 1)]
    # the setup record is a deleted row, seen only when deleted rows are asked for
    rows = _call(lite, 'get', collection='docs', filter=_filter(objectIds=['schema'], isDeleted=True))['rows']
    assert [(row['objectId'], row['isDeleted'], row['vectorSize']) for row in rows] == [('schema', True, 2)]


@pytest.mark.parametrize('repeated_chunk_id', [False, True])
def test_get_pages_past_one_hundred_chunks(lite, repeated_chunk_id):
    """Ordering is SQL's (objectId, chunkId, id) before the page is cut, whatever the insertion order."""
    _call(lite, 'ensure', collection='docs', dims=2)
    chunks = [_chunk('a', 0 if repeated_chunk_id else i, [1, 0], content=f'chunk {i}') for i in reversed(range(205))]
    # one batch: every chunk 0 of 'a' replaces 'a' once, before the inserts
    _call(lite, 'upsert', collection='docs', chunks=chunks)
    seen = []
    for offset, size in [(0, 100), (100, 100), (200, 5), (205, 0)]:
        page = _call(lite, 'get', collection='docs', filter=_filter(objectIds=['a']), limit=100, offset=offset)['rows']
        assert len(page) == size
        seen.extend(page)
    if repeated_chunk_id:
        assert [row['content'] for row in seen] == [f'chunk {i}' for i in reversed(range(205))]
    else:
        assert [row['chunkId'] for row in seen] == list(range(205))


def test_a_limit_over_the_cap_is_an_overflow(lite):
    _call(lite, 'ensure', collection='docs', dims=2)
    for op in ('get', 'keyword', 'search', 'list', 'paths'):
        args = {'collection': 'docs', 'limit': MAX_ROWS + 1, 'text': 'x', 'embedding': encode_embedding([1, 0])}
        with pytest.raises(DoorQueryFailure) as failure:
            lite.call(op, args, None)
        assert failure.value.kind == KIND_OVERFLOW


@pytest.mark.parametrize('op', ['get', 'keyword', 'search'])
def test_rows_leave_the_embedding_out_unless_asked(lite, op):
    # The node throws the embedding away; it is sent only with withEmbeddings: true
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0])])
    args = {'collection': 'docs', 'text': 'a', 'embedding': encode_embedding([1, 0])}
    (row,) = lite.call(op, args, None)[0]['rows']
    assert 'embedding' not in row
    (row,) = lite.call(op, dict(args, withEmbeddings=False), None)[0]['rows']
    assert 'embedding' not in row
    (row,) = lite.call(op, dict(args, withEmbeddings=True), None)[0]['rows']
    assert row['embedding'] == encode_embedding([1, 0])
    with pytest.raises(ValueError):
        lite.call(op, dict(args, withEmbeddings='yes'), None)


def test_the_byte_cap_counts_the_embedding_only_when_it_is_sent(lite, monkeypatch):
    # 256 dims: 1 KiB of float32, 1368 characters of base64. Without the embedding the row is far under 1000 bytes
    _call(lite, 'ensure', collection='docs', dims=256)
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 0, [0.5] * 256)])
    monkeypatch.setattr(vector, 'MAX_REPLY_BYTES', 1000)
    assert len(_call(lite, 'get', collection='docs')['rows']) == 1
    with pytest.raises(DoorQueryFailure) as failure:
        _call(lite, 'get', collection='docs', withEmbeddings=True)
    assert failure.value.kind == KIND_OVERFLOW


def test_a_result_over_the_byte_cap_is_an_overflow(lite, monkeypatch):
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0], content='x' * 500)])
    monkeypatch.setattr(vector, 'MAX_REPLY_BYTES', 200)
    with pytest.raises(DoorQueryFailure) as failure:
        _call(lite, 'get', collection='docs')
    assert failure.value.kind == KIND_OVERFLOW


@pytest.mark.parametrize('op', ['get', 'keyword', 'search'])
def test_an_unbounded_read_overflows_past_max_rows(lite, monkeypatch, op):
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(lite, 'upsert', collection='docs', chunks=[_chunk(f'o{i}', 0, [1, 0]) for i in range(4)])
    monkeypatch.setattr(vector, 'MAX_ROWS', 3)
    with pytest.raises(DoorQueryFailure) as failure:
        lite.call(op, {'collection': 'docs', 'limit': None, 'text': '', 'embedding': encode_embedding([1, 0])}, None)
    assert failure.value.kind == KIND_OVERFLOW


# ==== delete, set_deleted, list, paths (listing_live) ========================


def _seed(lite):
    """Three documents: a (1 chunk) and b (2 chunks) under /test, c under /other."""
    _call(lite, 'ensure', collection='docs', dims=3, model='test-model')
    _call(
        lite,
        'upsert',
        collection='docs',
        chunks=[
            _chunk('b', 1, [1, 0, 0], content='b1', parent='/test'),
            _chunk('a', 0, [1, 0, 0], content='a0', parent='/test'),
            _chunk('b', 0, [1, 0, 0], content='b0', parent='/test'),
            _chunk('c', 0, [1, 0, 0], content='c0', parent='/other'),
        ],
    )


def test_listing_has_one_row_per_document_in_object_id_order(lite):
    assert _call(lite, 'list', collection='docs') == {'items': [], 'total': 0}
    _seed(lite)
    assert _call(lite, 'list', collection='docs') == {
        'items': [
            {'objectId': 'a', 'parent': '/test', 'chunks': 1},
            {'objectId': 'b', 'parent': '/test', 'chunks': 2},
            {'objectId': 'c', 'parent': '/other', 'chunks': 1},
        ],
        'total': 3,
    }


def test_listing_filters_on_the_exact_parent(lite):
    _seed(lite)
    reply = _call(lite, 'list', collection='docs', parent='/test')
    assert ([item['objectId'] for item in reply['items']], reply['total']) == (['a', 'b'], 2)
    assert _call(lite, 'list', collection='docs', parent='/tes') == {'items': [], 'total': 0}


def test_listing_pages_in_order_and_never_lists_the_control_row(lite):
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(lite, 'upsert', collection='docs', chunks=[_chunk(f'doc-{i:02d}', 0, [1, 0]) for i in reversed(range(5))])
    pages = [_call(lite, 'list', collection='docs', offset=offset, limit=2) for offset in (0, 2, 4, 6)]
    assert [[item['objectId'] for item in page['items']] for page in pages] == [
        ['doc-00', 'doc-01'],
        ['doc-02', 'doc-03'],
        ['doc-04'],
        [],
    ]
    assert {page['total'] for page in pages} == {5}
    assert _call(lite, 'list', collection='docs', deleted=True) == {'items': [], 'total': 0}


def test_documents_move_between_the_active_list_and_the_trash(lite):
    _seed(lite)
    # the matched count is chunk rows: b has two
    assert _call(lite, 'set_deleted', collection='docs', objectIds=['b', 'never-stored'], deleted=True) == {
        'updated': 2
    }
    assert [item['objectId'] for item in _call(lite, 'list', collection='docs')['items']] == ['a', 'c']
    assert _call(lite, 'list', collection='docs', deleted=True) == {
        'items': [{'objectId': 'b', 'parent': '/test', 'chunks': 2}],
        'total': 1,
    }
    assert _call(lite, 'paths', collection='docs') == {'paths': {'/other': 'c', '/test': 'a'}}
    assert _call(lite, 'get', collection='docs', filter=_filter(objectIds=['b']))['rows'] == []
    assert _call(lite, 'set_deleted', collection='docs', objectIds=['b'], deleted=False) == {'updated': 2}
    assert [item['objectId'] for item in _call(lite, 'list', collection='docs')['items']] == ['a', 'b', 'c']
    assert _call(lite, 'set_deleted', collection='docs', objectIds=['never-stored'], deleted=True) == {'updated': 0}
    # delete is final: a later restore matches nothing
    assert _call(lite, 'delete', collection='docs', objectIds=['b']) == {'deleted': 2}
    assert _call(lite, 'set_deleted', collection='docs', objectIds=['b'], deleted=False) == {'updated': 0}


def test_counts_are_zero_without_a_collection(lite):
    assert _call(lite, 'set_deleted', collection='none', objectIds=['a'], deleted=True) == {'updated': 0}
    assert _call(lite, 'set_deleted', collection='none', objectIds=['a'], deleted=False) == {'updated': 0}
    assert _call(lite, 'delete', collection='none', objectIds=['a']) == {'deleted': 0}
    assert _call(lite, 'delete', collection='docs', objectIds=[]) == {'deleted': 0}


def test_delete_and_set_deleted_check_their_arguments(lite):
    _call(lite, 'ensure', collection='docs', dims=2)
    with pytest.raises(ValueError):
        _call(lite, 'set_deleted', collection='docs', objectIds=['a'], deleted='yes')
    with pytest.raises(ValueError):
        _call(lite, 'delete', collection='docs', objectIds='a')


def test_path_pages_count_paths_not_documents(lite):
    _call(lite, 'ensure', collection='docs', dims=2)
    pairs = (('x1', '/aa'), ('x2', '/aa'), ('x3', '/aa'), ('y', '/b'), ('z', '/c'))
    _call(lite, 'upsert', collection='docs', chunks=[_chunk(name, 0, [1, 0], parent=parent) for name, parent in pairs])
    assert _call(lite, 'paths', collection='docs', limit=2) == {'paths': {'/aa': 'x1', '/b': 'y'}}
    assert _call(lite, 'paths', collection='docs', offset=2, limit=2) == {'paths': {'/c': 'z'}}
    assert _call(lite, 'paths', collection='docs', offset=4, limit=2) == {'paths': {}}
    assert _call(lite, 'paths', collection='docs', parent='/aa') == {'paths': {'/aa': 'x1'}}
    assert _call(lite, 'paths', collection='docs', parent='/aa', offset=1) == {'paths': {}}
    assert _call(lite, 'paths', collection='docs', parent='/none') == {'paths': {}}
    assert _call(lite, 'paths', collection='none') == {'paths': {}}


def test_paths_list_a_document_whatever_its_chunk_ids(lite):
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('late', 1, [1, 0], parent='/late')])
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('early', 0, [1, 0], parent='/test')])
    assert _call(lite, 'paths', collection='docs') == {'paths': {'/late': 'late', '/test': 'early'}}
    assert _call(lite, 'list', collection='docs')['items'] == [
        {'objectId': 'early', 'parent': '/test', 'chunks': 1},
        {'objectId': 'late', 'parent': '/late', 'chunks': 1},
    ]


def test_paths_skip_the_schema_row_and_deleted_documents_and_key_a_null_parent_as_empty(lite):
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(
        lite,
        'upsert',
        collection='docs',
        chunks=[
            _chunk('a', 0, [1, 0], parent='/test'),
            _chunk('b', 0, [1, 0], parent='/other'),
            _chunk('n', 0, [1, 0]),
        ],
    )
    _call(lite, 'set_deleted', collection='docs', objectIds=['b'], deleted=True)
    assert _call(lite, 'paths', collection='docs') == {'paths': {'/test': 'a', '': 'n'}}


def test_objdir_pages_past_one_thousand_paths(lite):
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(
        lite,
        'upsert',
        collection='docs',
        chunks=[_chunk(f'obj-{i:04d}', 0, [1, 0], parent=f'/path-{i:04d}') for i in reversed(range(1005))],
    )
    seen = []
    for offset, size in [(0, 1000), (1000, 5), (1005, 0)]:
        page = _call(lite, 'paths', collection='docs', offset=offset, limit=1000)['paths']
        assert len(page) == size
        seen.extend(page.items())
    assert seen == [(f'/path-{i:04d}', f'obj-{i:04d}') for i in range(1005)]


# ==== render, drop ===========================================================


def test_render_builds_the_text_in_chunk_order(lite):
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(
        lite,
        'upsert',
        collection='docs',
        chunks=[_chunk('a', i, [1, 0], content=text) for i, text in [(2, 'C'), (0, 'A'), (1, 'B'), (3, None)]],
    )
    assert _call(lite, 'render', collection='docs', objectId='a') == {
        'text': 'ABC',
        'offset': 0,
        'total': 3,
        'next': None,
        # the setup record is row 1; the chunks are rows 2 to 5, in the order they were sent
        'version': _version_of([(2, 2, 'C'), (3, 0, 'A'), (4, 1, 'B'), (5, 3, None)]),
    }
    empty = {'text': '', 'offset': 0, 'total': 0, 'next': None, 'version': EMPTY_VERSION}
    assert _call(lite, 'render', collection='docs', objectId='none') == empty
    assert _call(lite, 'render', collection='none', objectId='a') == empty
    with pytest.raises(ValueError):
        _call(lite, 'render', collection='docs', objectId=None)


def _check_rendered_text(backend, collection):
    """
    Render answers exactly the document's text: chunkId order, no separator, a missing chunkId skipped.

    store_postgres's render of the same chunks is pinned in nodes/test/test_vector_store_writes_live.py.
    """
    texts = [(2, ' three\n'), (0, 'One, '), (5, 'five é😀'), (1, 'two'), (3, '')]
    _call(backend, 'ensure', collection=collection, dims=2)
    _call(
        backend,
        'upsert',
        collection=collection,
        chunks=[_chunk('a', i, [1, 0], content=text) for i, text in texts] + [_chunk('b', 0, [1, 0], content='other')],
    )
    body = _call(backend, 'render', collection=collection, objectId='a')
    assert (body['text'], body['next']) == ('One, two three\nfive é😀', None)


def test_render_joins_the_stored_chunks_in_chunk_order(lite):
    _check_rendered_text(lite, 'docs')


# a 2-byte, a 4-byte (astral, a surrogate pair in JSON's \u escapes), a 3-byte and a 1-byte character
RENDER_CHUNKS = ['aé', '\U0001f600', '中b', '\U00010348é']
RENDER_TEXT = ''.join(RENDER_CHUNKS)


def _render_pages(backend, length):
    """Read every page as rocketlib's NodeVector.render does, through JSON as the wire carries it."""
    pages, offset = [], 0
    while offset is not None:
        body = json.loads(
            json.dumps(_call(backend, 'render', collection='docs', objectId='a', offset=offset, length=length))
        )
        assert body['offset'] == offset and body['total'] == len(RENDER_TEXT)
        pages.append(body['text'])
        offset = body['next']
    return pages


@pytest.mark.parametrize('length', [1, 2, 3, 4, 5, 6, 7, 100, None])
def test_render_pages_reassemble_exactly_and_never_split_a_character(lite, length):
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(
        lite,
        'upsert',
        collection='docs',
        chunks=[_chunk('a', i, [1, 0], content=t) for i, t in enumerate(RENDER_CHUNKS)],
    )
    pages = _render_pages(lite, length)
    assert ''.join(pages) == RENDER_TEXT
    # characters, not bytes: every page but the last holds exactly `length` code points
    size = length or vector.RENDER_PAGE_CHARS
    assert [len(page) for page in pages[:-1]] == [size] * (len(pages) - 1)
    assert len(pages) == -(-len(RENDER_TEXT) // size)
    for page in pages:
        page.encode('utf-8')  # a lone surrogate (half an astral character) would not encode


def test_render_page_boundaries_around_multibyte_characters(lite):
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(
        lite,
        'upsert',
        collection='docs',
        chunks=[_chunk('a', i, [1, 0], content=t) for i, t in enumerate(RENDER_CHUNKS)],
    )

    def page(offset, length):
        return _call(lite, 'render', collection='docs', objectId='a', offset=offset, length=length)

    # the version: of the four chunks, rows 2 to 5 (the setup record is row 1)
    v = _version_of([(i + 2, i, t) for i, t in enumerate(RENDER_CHUNKS)])
    assert page(0, 3) == {'text': 'aé\U0001f600', 'offset': 0, 'total': 7, 'next': 3, 'version': v}
    assert page(2, 1) == {'text': '\U0001f600', 'offset': 2, 'total': 7, 'next': 3, 'version': v}
    assert page(3, 10) == {'text': '中b\U00010348é', 'offset': 3, 'total': 7, 'next': None, 'version': v}
    # at or past the end: an empty last page
    assert page(7, 2) == {'text': '', 'offset': 7, 'total': 7, 'next': None, 'version': v}
    assert page(99, None) == {'text': '', 'offset': 99, 'total': 7, 'next': None, 'version': v}


def test_render_length_is_capped_at_render_page_chars(lite, monkeypatch):
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(
        lite,
        'upsert',
        collection='docs',
        chunks=[_chunk('a', i, [1, 0], content=t) for i, t in enumerate(RENDER_CHUNKS)],
    )
    monkeypatch.setattr(vector, 'RENDER_PAGE_CHARS', 3)
    assert _call(lite, 'render', collection='docs', objectId='a')['next'] == 3
    assert _call(lite, 'render', collection='docs', objectId='a', length=50)['text'] == 'aé\U0001f600'
    assert vector.RENDER_PAGE_CHARS == 3 and len(''.join(_render_pages(lite, None))) == len(RENDER_TEXT)


@pytest.mark.parametrize(
    'args',
    [
        {'offset': -1},
        {'offset': 1.5},
        {'offset': '2'},
        {'offset': True},
        {'length': 0},
        {'length': -3},
        {'length': 2.0},
        {'length': '10'},
        {'length': False},
    ],
)
def test_render_refuses_a_bad_offset_or_length(lite, args):
    _call(lite, 'ensure', collection='docs', dims=2)
    with pytest.raises(ValueError, match='offset|length'):
        _call(lite, 'render', collection='docs', objectId='a', **args)


def test_render_whole_object_still_reads_every_chunk_once(lite):
    # The mutation pair: a page covering the whole object reads every chunk, in order, and is the whole text
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', i, [1, 0], content=str(i % 10)) for i in range(30)])
    body = _call(lite, 'render', collection='docs', objectId='a')
    assert body['text'] == ''.join(str(i % 10) for i in range(30)) and body['total'] == 30 and body['next'] is None


def test_render_keeps_the_highest_id_of_a_repeated_chunk_id(lite):
    # A second flush with no chunk 0 keeps the first one's rows, so chunk 1 is there twice: the later row is used
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(
        lite,
        'upsert',
        collection='docs',
        chunks=[_chunk('a', 0, [1, 0], content='A'), _chunk('a', 1, [1, 0], content='B')],
    )
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 1, [1, 0], content='Zz')])
    assert _call(lite, 'render', collection='docs', objectId='a') == {
        'text': 'AZz',
        'offset': 0,
        'total': 3,
        'next': None,
        'version': _version_of([(2, 0, 'A'), (3, 1, 'B'), (4, 1, 'Zz')]),
    }


def test_render_counts_a_nul_as_a_character(lite):
    # SQLite's length() stops at a NUL; the page counts characters as Python does
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(
        lite,
        'upsert',
        collection='docs',
        chunks=[_chunk('a', 0, [1, 0], content='a\x00b'), _chunk('a', 1, [1, 0], content='cd')],
    )
    assert _call(lite, 'render', collection='docs', objectId='a', offset=2, length=2) == {
        'text': 'bc',
        'offset': 2,
        'total': 5,
        'next': 4,
        'version': _version_of([(2, 0, 'a\x00b'), (3, 1, 'cd')]),
    }


# ==== render's version: pages of one document are of one version ============
#
# Each check takes the backend, the collection and ``stored``: what runs SQL on the database directly, past the door
# (as the database door may), so the version is held to the rows themselves. Pages are three characters, so a
# document of three chunks is three pages.

#: The document the version checks read: three chunks of three characters
VERSION_CHUNKS = ['abc', 'def', 'ghi']

#: The version of an object with no rows
EMPTY_VERSION = '0.' + '0' * 32


def _md5_hex(data):
    return hashlib.md5(data).hexdigest()


def _version_of(rows):
    """
    The render version the rule makes of an object's ``(id, chunkId, content)`` rows, written here apart from the door's.

    The row count, a dot, and the md5 of the rows' hashes joined by commas in
    id order, each row's hash md5("<id>:<chunkId>:<md5 of its content's UTF-8>"), a
    NULL content as ''.
    """
    if not rows:
        return EMPTY_VERSION
    hashes = [_md5_hex(f'{i}:{k}:{_md5_hex((c or "").encode("utf-8"))}'.encode()) for i, k, c in sorted(rows)]
    return f'{len(rows)}.{_md5_hex(",".join(hashes).encode())}'


def _old_version(rows):
    """What the version was before it was bound to the content: ``"<highest id>.<count>.<sum of ids>"``."""
    ids = [i for i, *_ in rows]
    return f'{max(ids, default=0)}.{len(ids)}.{sum(ids)}'


def _stored_rows(stored, collection):
    """Object ``a``'s ``(id, chunkId, content)`` rows, as the database holds them."""
    return [
        (int(i), int(k), c) for i, k, c in stored(f"SELECT id, chunkId, content FROM {collection} WHERE objectId = 'a'")
    ]


def _version_seed(backend, collection):
    """Object ``a``: :data:`VERSION_CHUNKS`, chunk ids 0, 1 and 2."""
    _call(backend, 'ensure', collection=collection, dims=2)
    _call(
        backend,
        'upsert',
        collection=collection,
        chunks=[_chunk('a', i, [1, 0], content=t) for i, t in enumerate(VERSION_CHUNKS)],
    )


def _page(backend, collection, offset, **version):
    """One three-character page of object ``a``, with ``version`` when it is given."""
    return _call(backend, 'render', collection=collection, objectId='a', offset=offset, length=3, **version)


def _stored_version(stored, collection):
    """The version as the rule makes it of object ``a``'s rows as the database holds them."""
    return _version_of(_stored_rows(stored, collection))


def _replace(backend, collection):
    # The same number of chunks, of the same lengths: only the new rows' ids tell the change
    _call(backend, 'delete', collection=collection, objectIds=['a'])
    _call(
        backend,
        'upsert',
        collection=collection,
        chunks=[_chunk('a', i, [1, 0], content=t) for i, t in enumerate(['abc', 'XYZ', 'ghi'])],
    )


def _append(backend, collection):
    _call(backend, 'upsert', collection=collection, chunks=[_chunk('a', 3, [1, 0], content='jkl')])


def _rewrite_chunk(backend, collection):
    # A later row of chunk 1: render keeps the highest id of a chunk, so the text changes
    _call(backend, 'upsert', collection=collection, chunks=[_chunk('a', 1, [1, 0], content='XYZ')])


def _delete(backend, collection):
    _call(backend, 'delete', collection=collection, objectIds=['a'])


#: Each change another writer may make between two pages, and the text a read from the first page gives after it
VERSION_CHANGES = {
    'replace': (_replace, 'abcXYZghi'),
    'append': (_append, 'abcdefghijkl'),
    'rewrite_chunk': (_rewrite_chunk, 'abcXYZghi'),
    'delete': (_delete, ''),
}


def _read_with_version(backend, collection):
    """Every page of object ``a``, the first without a version and each later one with the first's."""
    first = _page(backend, collection, 0)
    pages, offset = [first['text']], first['next']
    while offset is not None:
        body = _page(backend, collection, offset, version=first['version'])
        assert body['version'] == first['version']
        # Every page moves on, as the reader requires: a next that did not would ask for the same page for ever
        assert body['next'] is None or (isinstance(body['next'], int) and body['next'] > offset)
        pages.append(body['text'])
        offset = body['next']
    return first['version'], pages


def _check_version_stays(backend, collection, stored):
    version, pages = _read_with_version(backend, collection)
    assert version == _stored_version(stored, collection)
    assert pages == VERSION_CHUNKS
    # A trash mark changes no row's content and no row's id (render reads past it): the version and the text stay
    _call(backend, 'set_deleted', collection=collection, objectIds=['a'], deleted=True)
    assert _page(backend, collection, 3, version=version)['text'] == 'def'
    assert _read_with_version(backend, collection) == (version, pages)


def _check_version_changes(backend, collection, stored, change):
    apply, text = VERSION_CHANGES[change]
    version = _page(backend, collection, 0)['version']
    apply(backend, collection)
    # The next page is refused with a kind of its own, and its text is not sent: nothing of the new document
    with pytest.raises(DoorRefusal) as refused:
        _page(backend, collection, 3, version=version)
    assert getattr(refused.value, 'kind', None) == 'document_changed'
    assert 'changed while it was being read' in str(refused.value)
    assert not any(piece in str(refused.value) for piece in ('def', 'XYZ', 'jkl'))
    # Read again from the first page: the new version, and its pages pass with it
    again, pages = _read_with_version(backend, collection)
    assert again != version and again == _stored_version(stored, collection)
    assert ''.join(pages) == text


def _check_version_mismatch_refused(backend, collection, stored):
    version = _page(backend, collection, 0)['version']
    count, digest = version.split('.')
    flipped = digest[:-1] + ('0' if digest[-1] != '0' else '1')
    # The count off, the digest off by one digit, a leading zero (compared as a string, never read as a number), an
    # empty object's version and the longest a version may be (well formed, so refused as changed, never as a bad
    # argument)
    for wrong in (
        f'{int(count) + 1}.{digest}',
        f'{count}.{flipped}',
        f'0{count}.{digest}',
        EMPTY_VERSION,
        '9' * 19 + '.' + 'f' * 32,
    ):
        with pytest.raises(DoorRefusal) as refused:
            _page(backend, collection, 3, version=wrong)
        assert getattr(refused.value, 'kind', None) == 'document_changed'
    # The mutation pair: the object's own version passes, on the first page and a later one
    assert _page(backend, collection, 0, version=version)['text'] == 'abc'
    assert _page(backend, collection, 6, version=version)['text'] == 'ghi'


#: A well-formed digest, for the malformed versions built around one
_HEX = '0123456789abcdef' * 2

#: Versions that are not a run of at most 19 ASCII digits, a dot and 32 lowercase hex digits
MALFORMED_VERSIONS = [
    '',
    '1',
    '1.',
    '.' + _HEX,
    '1.' + _HEX[:-1],
    '1.' + _HEX + '0',
    '1.' + _HEX.upper(),
    '1..' + _HEX,
    '1.' + _HEX + '.1',
    ' 1.' + _HEX,
    '1.' + _HEX + ' ',
    '1.' + _HEX + '\n',
    '-1.' + _HEX,
    '+1.' + _HEX,
    '1e3.' + _HEX,
    '1,' + _HEX,
    '١.' + _HEX,
    '1.' + 'g' * 32,
    '1' * 20 + '.' + _HEX,
    # the shape a version had before it was bound to the content
    '1.2.3',
    "1.2.3' OR '1'='1",
    '1.' + _HEX[:20] + "' OR '1'='1",
    7,
    1.5,
    True,
    ['1.' + _HEX],
    {'version': '1.' + _HEX},
]


def _check_version_malformed_refused(backend, collection, version):
    with pytest.raises(ValueError, match='version'):
        _page(backend, collection, 0, version=version)
    with pytest.raises(ValueError, match='version'):
        _page(backend, collection, 3, version=version)


def _check_no_version_is_todays_reply(backend, collection, stored):
    version = _stored_version(stored, collection)
    assert _page(backend, collection, 0) == {'text': 'abc', 'offset': 0, 'total': 9, 'next': 3, 'version': version}
    # A null version is none
    assert _page(backend, collection, 3, version=None) == {
        'text': 'def',
        'offset': 3,
        'total': 9,
        'next': 6,
        'version': version,
    }
    # Past the end, and an object with no rows: an empty object's version
    assert _page(backend, collection, 9)['version'] == version
    assert _call(backend, 'render', collection=collection, objectId='none') == {
        'text': '',
        'offset': 0,
        'total': 0,
        'next': None,
        'version': EMPTY_VERSION,
    }


def _refused_as_changed(backend, collection, offset, version):
    """The page at ``offset`` asked with ``version`` is refused as changed, with no text."""
    with pytest.raises(DoorRefusal) as refused:
        _page(backend, collection, offset, version=version)
    assert getattr(refused.value, 'kind', None) == 'document_changed'


def _check_in_place_edit_changes_the_version(backend, collection, stored):
    # The database door can change a chunk's content in place, with plain SQL: no row id changes. Failing first:
    # the version was made of the ids alone, so page two passed and the read joined 'abc' to 'XYZ'
    before = _stored_rows(stored, collection)
    version = _page(backend, collection, 0)['version']
    stored(f"UPDATE {collection} SET content = 'XYZ' WHERE objectId = 'a' AND chunkId = 1")
    after = _stored_rows(stored, collection)
    assert sorted(i for i, *_ in before) == sorted(i for i, *_ in after)
    assert _old_version(before) == _old_version(after)
    _refused_as_changed(backend, collection, 3, version)
    again, pages = _read_with_version(backend, collection)
    assert again != version and again == _stored_version(stored, collection)
    assert ''.join(pages) == 'abcXYZghi'


def _check_swapped_content_changes_the_version(backend, collection, stored):
    # Two rows swap their content: the same ids and the same contents, in other rows. The digest binds each content
    # to its id, so the version changes; page three would otherwise read 'abc' where 'ghi' was
    version = _page(backend, collection, 0)['version']
    stored(
        f"UPDATE {collection} SET content = CASE chunkId WHEN 0 THEN 'ghi' WHEN 2 THEN 'abc' ELSE content END "
        "WHERE objectId = 'a'"
    )
    _refused_as_changed(backend, collection, 6, version)
    again, pages = _read_with_version(backend, collection)
    assert again != version and ''.join(pages) == 'ghidefabc'


def _check_swapped_chunk_ids_change_the_version(backend, collection, stored):
    # Failing first: two rows swap their chunkIds, the same ids and the same contents in another order of the text.
    # The digest bound each content to its id only, so the version stayed, page two passed, and the read joined
    # 'abc' (the old first chunk) to the new order's rest, a text that never existed. Each row's hash now binds its
    # chunkId too
    version = _page(backend, collection, 0)['version']
    stored(
        f'UPDATE {collection} SET chunkId = CASE chunkId WHEN 0 THEN 2 WHEN 2 THEN 0 ELSE chunkId END '
        "WHERE objectId = 'a'"
    )
    _refused_as_changed(backend, collection, 3, version)
    again, pages = _read_with_version(backend, collection)
    assert again != version and again == _stored_version(stored, collection) and ''.join(pages) == 'ghidefabc'


#: Two sets of object ``a``'s rows, ``(id, chunkId, content)``, of one highest id, row count and sum of ids (6, 3,
#: 13) and different text: what four PostgreSQL writers whose ids are taken at INSERT and committed out of order
#: leave between two pages (see the live four-writer case)
EQUAL_TRIPLE_BEFORE = [(3, 0, 'abc'), (4, 1, 'def'), (6, 2, 'ghi')]
EQUAL_TRIPLE_AFTER = [(2, 1, 'XYZ'), (5, 0, 'uvw'), (6, 2, 'ghi')]


def _insert_rows(stored, collection, rows):
    values = ', '.join(f"({i}, '{content}', 'a', {chunk})" for i, chunk, content in rows)
    stored(f'INSERT INTO {collection} (id, content, objectId, chunkId) VALUES {values}')


def _check_equal_triple_row_sets_change_the_version(backend, collection, stored):
    # Failing first: both sets made the version '6.3.13', so page two of the second passed after page one of the
    # first, and the read joined 'abc' to 'XYZghi'
    _call(backend, 'ensure', collection=collection, dims=2)
    _insert_rows(stored, collection, EQUAL_TRIPLE_BEFORE)
    before = _stored_rows(stored, collection)
    first = _page(backend, collection, 0)
    assert first['text'] == 'abc'
    stored(f"DELETE FROM {collection} WHERE objectId = 'a' AND id IN (3, 4)")
    _insert_rows(stored, collection, EQUAL_TRIPLE_AFTER[:2])
    after = _stored_rows(stored, collection)
    assert _old_version(before) == _old_version(after) == '6.3.13'
    _refused_as_changed(backend, collection, 3, first['version'])
    assert first['version'] == _version_of(before)
    again, pages = _read_with_version(backend, collection)
    assert again != first['version'] and again == _version_of(after) and ''.join(pages) == 'uvwXYZghi'


def _check_recreate(backend, collection, stored, chunks):
    """
    Read page one, drop the collection and make it again with ``chunks``: the new rows take the same ids.

    Returns page one's version and the rows before and after.
    """
    before = _stored_rows(stored, collection)
    version = _page(backend, collection, 0)['version']
    _call(backend, 'drop', collection=collection)
    _call(backend, 'ensure', collection=collection, dims=2)
    _call(
        backend,
        'upsert',
        collection=collection,
        chunks=[_chunk('a', i, [1, 0], content=t) for i, t in enumerate(chunks)],
    )
    after = _stored_rows(stored, collection)
    assert sorted(i for i, *_ in before) == sorted(i for i, *_ in after)
    return version, before, after


def _check_recreate_with_other_content_changes_the_version(backend, collection, stored):
    # Failing first: the new rows reuse the ids, so the version of the ids alone was the same and page two passed
    version, before, after = _check_recreate(backend, collection, stored, ['uvw', 'XYZ', 'rst'])
    assert _old_version(before) == _old_version(after)
    _refused_as_changed(backend, collection, 3, version)
    again, pages = _read_with_version(backend, collection)
    assert again != version and again == _version_of(after) and ''.join(pages) == 'uvwXYZrst'


def _check_recreate_with_the_same_content_keeps_the_version(backend, collection, stored):
    # The same ids and the same content: the same version, and page two passes. Harmless: its text is the same
    version, _, after = _check_recreate(backend, collection, stored, VERSION_CHUNKS)
    assert _page(backend, collection, 0)['version'] == version == _version_of(after)
    assert _page(backend, collection, 3, version=version)['text'] == 'def'


def _sqlite_stored(db_path):
    def stored(sql):
        raw = _raw(db_path)
        try:
            with raw:
                return raw.execute(sql).fetchall()
        finally:
            raw.close()

    return stored


def test_render_version_stays_across_the_pages_of_an_unchanged_object(lite, db_path):
    _version_seed(lite, 'docs')
    _check_version_stays(lite, 'docs', _sqlite_stored(db_path))


@pytest.mark.parametrize('change', list(VERSION_CHANGES))
def test_render_version_changes_and_a_later_page_is_refused_when_the_object_changes(lite, db_path, change):
    _version_seed(lite, 'docs')
    _check_version_changes(lite, 'docs', _sqlite_stored(db_path), change)


def test_render_refuses_a_version_that_is_not_the_objects(lite, db_path):
    _version_seed(lite, 'docs')
    _check_version_mismatch_refused(lite, 'docs', _sqlite_stored(db_path))
    # An absent collection holds no rows: a version other than an empty object's is refused there too
    with pytest.raises(DoorRefusal):
        _call(lite, 'render', collection='none', objectId='a', version='3.' + _HEX)


@pytest.mark.parametrize('version', MALFORMED_VERSIONS)
def test_render_refuses_a_malformed_version_as_a_bad_argument(lite, version):
    _version_seed(lite, 'docs')
    _check_version_malformed_refused(lite, 'docs', version)


def test_render_without_a_version_answers_as_before_with_the_version_added(lite, db_path):
    _version_seed(lite, 'docs')
    _check_no_version_is_todays_reply(lite, 'docs', _sqlite_stored(db_path))


def test_render_version_changes_when_a_chunk_is_edited_in_place_between_pages(lite, db_path):
    _version_seed(lite, 'docs')
    _check_in_place_edit_changes_the_version(lite, 'docs', _sqlite_stored(db_path))


def test_render_version_changes_when_two_rows_swap_their_content(lite, db_path):
    _version_seed(lite, 'docs')
    _check_swapped_content_changes_the_version(lite, 'docs', _sqlite_stored(db_path))


def test_render_version_changes_when_two_rows_swap_fractional_sqlite_chunk_ids(lite, db_path):
    # Failing first: SQLite keeps 0.25 and 0.75 in the INTEGER chunkId column, and the row hash cut both to 0, so
    # swapping them between pages kept the version and the reader joined 'A' to the new order's rest
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', i, [1, 0], content=t) for i, t in enumerate('AB')])
    stored = _sqlite_stored(db_path)
    stored("UPDATE docs SET chunkId = CASE chunkId WHEN 0 THEN 0.25 WHEN 1 THEN 0.75 END WHERE objectId = 'a'")
    first = _call(lite, 'render', collection='docs', objectId='a', offset=0, length=1)
    assert first['text'] == 'A'
    stored("UPDATE docs SET chunkId = CASE chunkId WHEN 0.25 THEN 0.75 WHEN 0.75 THEN 0.25 END WHERE objectId = 'a'")
    with pytest.raises(DoorRefusal) as refused:
        _call(lite, 'render', collection='docs', objectId='a', offset=1, length=1, version=first['version'])
    assert getattr(refused.value, 'kind', None) == 'document_changed'
    # A whole-number position is still written as Postgres writes it
    assert vector._place_text(3) == vector._place_text(3.0) == '3' and vector._place_text(0.25) == '0.25'


def test_render_version_changes_when_two_rows_swap_their_chunk_ids(lite, db_path):
    _version_seed(lite, 'docs')
    _check_swapped_chunk_ids_change_the_version(lite, 'docs', _sqlite_stored(db_path))


def test_render_version_tells_apart_two_row_sets_of_one_highest_id_count_and_id_sum(lite, db_path):
    _check_equal_triple_row_sets_change_the_version(lite, 'docs', _sqlite_stored(db_path))


def test_render_reads_rows_whose_ids_are_near_2_to_the_62_with_no_version_asked(lite, db_path):
    # Failing first: the version summed the ids, and SQLite's SUM of 2**62 and 2**62 + 1 fails the statement with
    # "integer overflow", so the render failed even with no version asked. The digest does no integer arithmetic
    _call(lite, 'ensure', collection='docs', dims=2)
    big = 2**62
    rows = [(big, 0, 'abc'), (big + 1, 1, 'def')]
    _insert_rows(_sqlite_stored(db_path), 'docs', rows)
    version = _version_of(rows)
    assert _call(lite, 'render', collection='docs', objectId='a') == {
        'text': 'abcdef',
        'offset': 0,
        'total': 6,
        'next': None,
        'version': version,
    }
    # In pages, the later one asked with the first's version
    first = _page(lite, 'docs', 0)
    assert first['text'] == 'abc' and first['version'] == version
    assert _page(lite, 'docs', 3, version=version)['text'] == 'def'


def test_render_version_changes_when_the_collection_is_made_again_with_other_content(lite, db_path):
    _version_seed(lite, 'docs')
    _check_recreate_with_other_content_changes_the_version(lite, 'docs', _sqlite_stored(db_path))


def test_render_version_stays_when_the_collection_is_made_again_with_the_same_content(lite, db_path):
    _version_seed(lite, 'docs')
    _check_recreate_with_the_same_content_keeps_the_version(lite, 'docs', _sqlite_stored(db_path))


def test_keyword_pages_in_a_stable_order(lite):
    _call(lite, 'ensure', collection='docs', dims=2)
    # inserted out of order, with a repeated chunkId (ordered by id) and non-matching rows between
    chunks = [
        _chunk('c', 1, [1, 0], content='hit c1'),
        _chunk('a', 0, [1, 0], content='hit a0'),
        _chunk('b', 0, [1, 0], content='miss'),
        _chunk('b', 2, [1, 0], content='hit b2'),
        _chunk('b', 2, [1, 0], content='hit b2 again'),
        _chunk('a', 1, [1, 0], content='hit a1'),
        _chunk('c', 0, [1, 0], content='hit c0'),
    ]
    _call(lite, 'upsert', collection='docs', chunks=chunks)
    whole = _call(lite, 'keyword', collection='docs', text='hit', limit=None)['rows']
    assert [(r['objectId'], r['chunkId'], r['content']) for r in whole] == [
        ('a', 0, 'hit a0'),
        ('a', 1, 'hit a1'),
        ('b', 2, 'hit b2'),
        ('b', 2, 'hit b2 again'),
        ('c', 0, 'hit c0'),
        ('c', 1, 'hit c1'),
    ]
    for size in (1, 2, 4):
        paged = []
        for offset in range(0, 8, size):
            paged += _call(lite, 'keyword', collection='docs', text='hit', limit=size, offset=offset)['rows']
        assert [r['id'] for r in paged] == [r['id'] for r in whole]
    # the filter's offset applies when the argument is absent; the argument wins
    rows = _call(lite, 'keyword', collection='docs', text='hit', filter=_filter(limit=2, offset=3))['rows']
    assert _ids(rows) == [('b', 2), ('c', 0)]
    rows = _call(lite, 'keyword', collection='docs', text='hit', offset=5, filter=_filter(limit=2, offset=3))['rows']
    assert _ids(rows) == [('c', 1)]
    with pytest.raises(ValueError):
        _call(lite, 'keyword', collection='docs', text='hit', offset=-1)


def test_a_keyword_match_over_the_row_cap_reads_in_pages(lite, monkeypatch):
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(lite, 'upsert', collection='docs', chunks=[_chunk(f'o{i}', 0, [1, 0], content='hit') for i in range(5)])
    monkeypatch.setattr(vector, 'MAX_ROWS', 3)
    with pytest.raises(DoorQueryFailure) as failure:
        _call(lite, 'keyword', collection='docs', text='hit', limit=None)
    assert failure.value.kind == KIND_OVERFLOW
    pages = [_call(lite, 'keyword', collection='docs', text='hit', limit=3, offset=o)['rows'] for o in (0, 3)]
    assert [r['objectId'] for page in pages for r in page] == [f'o{i}' for i in range(5)]


def test_drop_removes_the_collection_and_its_metric(lite, db_path):
    _call(lite, 'ensure', collection='docs', dims=2, metric='l2')
    assert _call(lite, 'drop', collection='docs') == {}
    assert _call(lite, 'info', collection='docs')['exists'] is False
    with _raw(db_path) as raw:
        assert raw.execute('SELECT COUNT(*) FROM "rocketride.vector"').fetchone() == (0,)
    assert _call(lite, 'ensure', collection='docs', dims=5)['created'] is True
    assert _call(lite, 'drop', collection='never') == {}


# ==== the handle =============================================================


def test_the_handle(lite):
    assert lite.dialect == 'sqlite'
    assert lite.in_transaction is False
    # 'begin' is the vector door's own operation since the handle's transaction (it was the unknown one here): a
    # graph operation is not one of the vector door's
    with pytest.raises(DoorRefusal, match='no operation'):
        lite.call('query', {}, None)
    with pytest.raises(ValueError):
        lite.call('info', ['docs'], None)
    _call(lite, 'info', collection='docs')
    lite.close()
    lite.close()
    with pytest.raises(DoorRefusal, match='closed'):
        _call(lite, 'info', collection='docs')


def test_another_dialect_is_refused():
    with pytest.raises(DoorRefusal, match='mysql'):
        VectorBackend(Target(key='k', kind='org', owner_id='o', org_id='o', dialect='mysql', url='mysql://x'))


def test_a_sqlite_failure_names_no_statement(lite, db_path):
    _call(lite, 'ensure', collection='docs', dims=2)
    with _raw(db_path) as raw:
        raw.execute('ALTER TABLE docs RENAME COLUMN parent TO parent_gone')
    with pytest.raises(DoorQueryFailure) as failure:
        _call(lite, 'paths', collection='docs', parent='/secret/value')
    assert failure.value.kind == KIND_QUERY
    assert 'SELECT' not in str(failure.value) and '/secret/value' not in str(failure.value)


# ==== The SQLite file is the owner's alone ==================================


def test_the_vector_connection_cannot_attach_another_file_or_name_its_own(lite, tmp_path):
    # Two inputs, on the vector door's own SQLite connection: ATTACH another owner's file, and
    # pragma_database_list naming this file's path. Each is denied by sqlite_guard's authorizer
    _call(lite, 'ensure', collection='docs', dims=2)
    other = tmp_path / 'org.sqlite'
    with sqlite3.connect(str(other)) as raw:
        raw.execute('CREATE TABLE t (x)')
        raw.execute('INSERT INTO t VALUES (1)')
    conn = lite._connection()
    for statement in (
        f"ATTACH DATABASE '{other.as_posix()}' AS o",
        f"ATTACH DATABASE '{(tmp_path / 'new.sqlite').as_posix()}' AS n",
        'SELECT file FROM pragma_database_list',
        'PRAGMA database_list',
    ):
        with pytest.raises(sqlite3.DatabaseError):
            conn.execute(statement).fetchall()
    assert not (tmp_path / 'new.sqlite').exists()


def test_the_guarded_vector_connection_still_runs_every_store_operation(lite, db_path):
    # The mutation pair: the store's own statements (sqlite_master, json_each, its metadata table) and the
    # allowed catalog pragmas all still work on the guarded connection
    _call(lite, 'ensure', collection='docs', dims=2, metric='l2')
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0], parent='/p'), _chunk('b', 0, [0, 1])])
    assert _call(lite, 'info', collection='docs', count=True)['count'] == 3
    assert len(_call(lite, 'search', collection='docs', embedding=encode_embedding([1, 0]))['rows']) == 2
    assert _ids(_call(lite, 'get', collection='docs', filter=_filter(objectIds=['a']))['rows']) == [('a', 0)]
    assert _call(lite, 'paths', collection='docs')['paths'] == {'/p': 'a', '': 'b'}
    assert _call(lite, 'set_deleted', collection='docs', objectIds=['b'], deleted=True) == {'updated': 1}
    assert _call(lite, 'delete', collection='docs', objectIds=['b']) == {'deleted': 1}
    conn = lite._connection()
    assert [row[1] for row in conn.execute('PRAGMA table_info(docs)')][:2] == ['id', 'content']
    assert _call(lite, 'drop', collection='docs') == {}


# ==== Numbers past what a float or a 64-bit integer holds ====================


@pytest.mark.parametrize(
    'op, args',
    [
        ('search', {'minScore': 10**400}),
        ('search', {'exactRetryBelow': 10**400}),
        ('get', {'offset': 10**400}),
        ('keyword', {'offset': 10**400, 'text': 'a'}),
        ('list', {'offset': 10**400}),
        ('get', {'filter': {'minChunkId': 10**400}}),
        ('upsert', {'chunks': [_chunk('a', 0, [1, 0], permissionId=10**400)]}),
    ],
)
def test_a_huge_number_is_a_value_error_not_an_overflow_error(lite, op, args):
    # 10**400 is valid JSON. float() of it, or binding it to SQLite, raised OverflowError: a transport failure
    _call(lite, 'ensure', collection='docs', dims=2)
    with pytest.raises(ValueError):
        lite.call(op, dict({'collection': 'docs', 'embedding': encode_embedding([1, 0])}, **args), None)
    # the handle still works
    assert _call(lite, 'info', collection='docs')['exists'] is True


# ==== The SQLite operation deadline ==========================================


@pytest.fixture
def steps_of_one(monkeypatch):
    """The progress handler looks at the deadline at every SQLite step (set before the connection opens)."""
    monkeypatch.setattr(vector, 'SQLITE_PROGRESS_STEPS', 1)


def test_a_sqlite_operation_past_its_deadline_is_interrupted_as_a_timeout(steps_of_one, db_path, monkeypatch):
    backend = VectorBackend(_sqlite_target(db_path))
    try:
        _call(backend, 'ensure', collection='docs', dims=2)
        monkeypatch.setattr(vector, 'OPERATION_SECONDS', -1.0)
        with pytest.raises(DoorQueryFailure) as failure:
            _call(backend, 'info', collection='docs', count=True)
        assert failure.value.kind == KIND_TIMEOUT
        assert 'seconds' in str(failure.value)
        # the rollback is never interrupted, and the connection stays usable
        monkeypatch.setattr(vector, 'OPERATION_SECONDS', 30.0)
        assert _call(backend, 'info', collection='docs')['exists'] is True
        assert not backend._connection().in_transaction
    finally:
        backend.close()


def test_a_sqlite_cancel_from_another_thread_interrupts_the_running_statement(db_path, monkeypatch):
    # Failing first: nothing stopped a SQLite statement before its deadline. cancel() interrupts it
    # (SQLite's own interrupt): the operation answers timeout, and the connection serves the next operation
    endless = 'WITH RECURSIVE r(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM r) SELECT COUNT(*) FROM r'
    backend = VectorBackend(_sqlite_target(db_path))
    try:
        _call(backend, 'ensure', collection='docs', dims=2)
        monkeypatch.setitem(vector.SQLITE_SQL, 'count_documents', endless)
        running = threading.Event()
        first = backend._connection()
        first.set_trace_callback(lambda sql: running.set() if 'WITH RECURSIVE' in sql else None)
        thread, box = _in_thread(lambda: _call(backend, 'info', collection='docs', count=True))
        assert running.wait(5)
        backend.cancel()
        backend.cancel()
        thread.join(5)
        assert not thread.is_alive()
        assert isinstance(box.get('error'), DoorQueryFailure) and box['error'].kind == KIND_TIMEOUT
        assert _call(backend, 'info', collection='docs')['exists'] is True
        assert backend._connection() is first
    finally:
        backend.close()


def test_a_sqlite_operation_within_its_deadline_runs(steps_of_one, db_path):
    # The mutation pair: the handler at every step changes nothing while the deadline holds
    backend = VectorBackend(_sqlite_target(db_path))
    try:
        _call(backend, 'ensure', collection='docs', dims=2)
        _call(backend, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0])])
        assert len(_call(backend, 'search', collection='docs', embedding=encode_embedding([1, 0]))['rows']) == 1
    finally:
        backend.close()


# ==== An explicit isDeleted null is stored NULL ==============================


def test_an_explicit_null_is_deleted_is_stored_null_and_never_read_as_active(lite, db_path):
    # Before the door the driver stored NULL, which no active-only read returns; only a missing key is False
    _call(lite, 'ensure', collection='docs', dims=2)
    nulled = _chunk('n', 0, [1, 0], isDeleted=None)
    missing = _chunk('m', 0, [1, 0])
    assert 'isDeleted' in nulled and 'isDeleted' not in missing
    _call(lite, 'upsert', collection='docs', chunks=[nulled, missing])
    with _raw(db_path) as raw:
        stored = dict(raw.execute("SELECT objectId, isDeleted FROM docs WHERE objectId <> 'schema'").fetchall())
    assert stored == {'n': None, 'm': 0}

    assert _ids(_call(lite, 'get', collection='docs')['rows']) == [('m', 0)]
    assert _ids(_call(lite, 'search', collection='docs', embedding=encode_embedding([1, 0]))['rows']) == [('m', 0)]
    assert _ids(_call(lite, 'keyword', collection='docs', text='')['rows']) == [('m', 0)]
    assert [item['objectId'] for item in _call(lite, 'list', collection='docs')['items']] == ['m']
    # isDeleted true reads both states, the NULL one too, as Postgres's dropped clause does
    rows = _call(lite, 'get', collection='docs', filter=_filter(isDeleted=True, objectIds=['n']))['rows']
    assert [(row['objectId'], row['isDeleted']) for row in rows] == [('n', None)]


# ==== The handle's own transaction (SQLite) ====================================


def _other_view(db_path):
    """What another connection sees committed."""
    with _raw(db_path) as raw:
        return [row[0] for row in raw.execute("SELECT objectId FROM docs WHERE objectId <> 'schema' ORDER BY objectId")]


def test_an_upsert_sliced_in_a_transaction_is_all_or_nothing_on_rollback(lite, db_path):
    _call(lite, 'ensure', collection='docs', dims=2)
    assert _call(lite, 'begin') == {'inTransaction': True}
    assert lite.in_transaction is True
    assert _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0])]) == {'written': 1}
    # the operation ran inside the handle's transaction: nothing is committed yet
    assert _other_view(db_path) == []
    # the second slice fails (another vector size): the door's own refusal undoes that slice alone
    with pytest.raises(DoorRefusal, match='vector size'):
        _call(lite, 'upsert', collection='docs', chunks=[_chunk('b', 0, [1, 0, 0])])
    assert lite.in_transaction is True
    assert _ids(_call(lite, 'get', collection='docs')['rows']) == [('a', 0)]
    assert _call(lite, 'rollback') == {'inTransaction': False}
    assert lite.in_transaction is False
    assert _call(lite, 'get', collection='docs')['rows'] == []
    assert _other_view(db_path) == []


def test_an_upsert_sliced_in_a_transaction_keeps_both_slices_on_commit(lite, db_path):
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(lite, 'begin')
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0])])
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 1, [0, 1])])
    assert _other_view(db_path) == []
    assert _call(lite, 'commit') == {'inTransaction': False}
    assert _other_view(db_path) == ['a', 'a']
    # outside a transaction every operation commits on its own, as before
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('b', 0, [1, 0])])
    assert _other_view(db_path) == ['a', 'a', 'b']


def test_commit_or_rollback_without_a_transaction_is_no_transaction(lite):
    for op in ('commit', 'rollback'):
        with pytest.raises(DoorQueryFailure) as failure:
            _call(lite, op)
        assert failure.value.kind == KIND_NO_TRANSACTION


def test_a_second_begin_is_refused(lite):
    _call(lite, 'begin')
    with pytest.raises(DoorRefusal, match='already open'):
        _call(lite, 'begin')
    _call(lite, 'rollback')


def test_close_rolls_back_the_transaction(db_path):
    backend = VectorBackend(_sqlite_target(db_path))
    _call(backend, 'ensure', collection='docs', dims=2)
    _call(backend, 'begin')
    _call(backend, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0])])
    backend.close()
    assert _other_view(db_path) == []


def test_a_timeout_inside_the_transaction_aborts_it_as_postgres_would(steps_of_one, db_path, monkeypatch):
    # A statement over its bound inside the transaction is 'aborted', and the handle stays aborted until a
    # rollback or a commit (aborted_commit), so a later operation can never commit alone
    backend = VectorBackend(_sqlite_target(db_path))
    try:
        _call(backend, 'ensure', collection='docs', dims=2)
        _call(backend, 'begin')
        _call(backend, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0])])
        monkeypatch.setattr(vector, 'OPERATION_SECONDS', -1.0)
        with pytest.raises(DoorQueryFailure) as failure:
            _call(backend, 'get', collection='docs')
        assert failure.value.kind == KIND_ABORTED
        assert 'seconds' in str(failure.value) and 'begin again' in str(failure.value)
        monkeypatch.setattr(vector, 'OPERATION_SECONDS', 30.0)
        assert backend.in_transaction is True
        for op, args in (('get', {}), ('upsert', {'chunks': [_chunk('b', 0, [1, 0])]})):
            with pytest.raises(DoorQueryFailure) as failure:
                backend.call(op, dict(args, collection='docs'), None)
            assert failure.value.kind == KIND_ABORTED
        with pytest.raises(DoorQueryFailure) as failure:
            _call(backend, 'commit')
        assert failure.value.kind == KIND_ABORTED_COMMIT
        assert backend.in_transaction is False
        assert _other_view(db_path) == []
        # the handle goes on outside a transaction
        _call(backend, 'upsert', collection='docs', chunks=[_chunk('c', 0, [1, 0])])
        assert _other_view(db_path) == ['c']
    finally:
        backend.close()


def test_a_rollback_clears_an_aborted_transaction(steps_of_one, db_path, monkeypatch):
    backend = VectorBackend(_sqlite_target(db_path))
    try:
        _call(backend, 'ensure', collection='docs', dims=2)
        _call(backend, 'begin')
        monkeypatch.setattr(vector, 'OPERATION_SECONDS', -1.0)
        with pytest.raises(DoorQueryFailure):
            _call(backend, 'get', collection='docs')
        monkeypatch.setattr(vector, 'OPERATION_SECONDS', 30.0)
        assert _call(backend, 'rollback') == {'inTransaction': False}
        assert _call(backend, 'get', collection='docs') == {'rows': []}
    finally:
        backend.close()


def test_a_database_failure_inside_the_transaction_aborts_it_as_postgres_would(lite, db_path, monkeypatch):
    # On Postgres a failed statement leaves the transaction aborted; SQLite answers the same way
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(lite, 'begin')
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0])])
    broken = 'SELECT * FROM {collection} WHERE no_such_column = 1 {where_clause} LIMIT ? OFFSET ?'
    monkeypatch.setitem(vector.SQLITE_SQL, 'get_documents', broken)
    with pytest.raises(DoorQueryFailure) as failure:
        _call(lite, 'get', collection='docs', filter=_filter(isDeleted=True))
    assert failure.value.kind == KIND_QUERY and 'begin again' in str(failure.value)
    monkeypatch.undo()
    with pytest.raises(DoorQueryFailure) as failure:
        _call(lite, 'get', collection='docs')
    assert failure.value.kind == KIND_ABORTED
    with pytest.raises(DoorQueryFailure) as failure:
        _call(lite, 'commit')
    assert failure.value.kind == KIND_ABORTED_COMMIT
    assert _other_view(db_path) == []


# ==== The reply and time limits ==============================================


def test_a_result_over_the_reply_limit_is_refused_as_overflow(lite):
    # Four chunks of three tenths of the reply's limit: each upsert is within a request, three of them are within a
    # reply and the four together are past MAX_REPLY_BYTES. Nothing of the result is returned and the words name the
    # limit; a page within it, and every render page, is answered
    _call(lite, 'ensure', collection='docs', dims=2)
    big = 'x' * (MAX_REPLY_BYTES * 3 // 10)
    for i in range(4):
        _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', i, [1, 0], content=big)])
    with pytest.raises(DoorQueryFailure) as failure:
        _call(lite, 'get', collection='docs')
    assert failure.value.kind == KIND_OVERFLOW and str(MAX_REPLY_BYTES) in str(failure.value)
    assert len(_call(lite, 'get', collection='docs', limit=3)['rows']) == 3
    pages, offset = [], 0
    while offset is not None:
        body = _call(lite, 'render', collection='docs', objectId='a', offset=offset)
        assert len(json.dumps(body)) <= MAX_REPLY_BYTES
        pages.append(body['text'])
        offset = body['next']
    assert ''.join(pages) == big * 4 and len(pages) == -(-len(big) * 4 // vector.RENDER_PAGE_CHARS)


def test_a_render_page_of_the_widest_characters_fits_one_reply(lite):
    # An astral character is 12 bytes of JSON (two \u escapes): a whole page of them is still one reply
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(
        lite,
        'upsert',
        collection='docs',
        chunks=[_chunk('a', 0, [1, 0], content='\U0001f600' * (vector.RENDER_PAGE_CHARS + 1000))],
    )
    body = _call(lite, 'render', collection='docs', objectId='a')
    assert len(body['text']) == vector.RENDER_PAGE_CHARS and len(json.dumps(body)) <= MAX_REPLY_BYTES


def test_render_reads_a_page_from_the_middle_and_past_the_end(lite):
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', i, [1, 0], content='abcde') for i in range(200)])
    version = _version_of([(i, i - 2, 'abcde') for i in range(2, 202)])
    page = _call(lite, 'render', collection='docs', objectId='a', offset=500, length=7)
    assert page == {'text': 'abcdeab', 'offset': 500, 'total': 1000, 'next': 507, 'version': version}
    end = _call(lite, 'render', collection='docs', objectId='a', offset=1000, length=5)
    assert end == {'text': '', 'offset': 1000, 'total': 1000, 'next': None, 'version': version}


def test_render_version_is_the_documented_digest_whatever_the_rows_order():
    # A NULL content is '', a NUL and astral characters are hashed as their UTF-8, and the rows are taken in id order
    rows = [(9, 3, 'ghi'), (2, 0, None), (2**62, 1, 'a\x00b'), (5, 2, '\U0001f600é')]
    assert vector._version(rows) == vector._version(list(reversed(rows))) == _version_of(rows)
    assert vector._version([]) == EMPTY_VERSION
    # Swapping two rows' content changes it, and so does swapping two rows' chunkIds
    assert vector._version([(9, 3, None), (2, 0, 'ghi'), (2**62, 1, 'a\x00b'), (5, 2, '\U0001f600é')]) != _version_of(
        rows
    )
    assert vector._version([(9, 0, 'ghi'), (2, 3, None), (2**62, 1, 'a\x00b'), (5, 2, '\U0001f600é')]) != _version_of(
        rows
    )


# ==== A collection named as a pragma function =================================


@pytest.mark.parametrize('name', ['pragma_stats', 'pragma_threads', 'Pragma_Database_List'])
def test_a_collection_named_as_a_denied_pragma_function_is_refused_on_sqlite(lite, db_path, name):
    # Failing first: it was created, and every read of it then denied by the SQLite guard
    with pytest.raises(DoorRefusal, match='SQLite pragma function'):
        _call(lite, 'ensure', collection=name, dims=2)
    tables = [row[0] for row in _raw(db_path).execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    assert name.lower() not in [table.lower() for table in tables]


def test_a_collection_only_starting_with_pragma_is_created_and_read_on_sqlite(lite):
    # The mutation pair: pragma_docs names no pragma, so the guard reads it, and the door creates it
    assert _call(lite, 'ensure', collection='pragma_docs', dims=2)['created'] is True
    _call(lite, 'upsert', collection='pragma_docs', chunks=[_chunk('a', 0, [1, 0])])
    assert _ids(_call(lite, 'get', collection='pragma_docs')['rows']) == [('a', 0)]


# ==== Postgres: the statements and the connect ================================


def test_pg_search_statements_are_pgvector_stores():
    for key, statement in SEARCH_SQL.items():
        if key == 'semantic_search_exact':
            # the one change: the door's own filter and order name pg_catalog's operators and type (the node owns the
            # search_path)
            statement = statement.replace(
                "WHERE distance < 'Infinity'::float8 ORDER BY distance + 0 LIMIT %s",
                "WHERE (distance OPERATOR(pg_catalog.<) 'Infinity'::pg_catalog.float8) "
                'ORDER BY (distance OPERATOR(pg_catalog.+) 0) LIMIT %s',
            )
            assert statement != SEARCH_SQL[key]
        assert PG_SQL[key] == statement, key


@pytest.mark.parametrize(
    'name, named',
    [
        ('docs', 'public."docs"'),
        ('MyDocs', 'public."mydocs"'),
        ('user', 'public."user"'),
        ('pg_class', 'public."pg_class"'),
    ],
)
def test_pg_a_collection_is_named_quoted_in_public_folded_as_an_unquoted_name_folds(name, named):
    # A reserved word (user, order) is still the collection's table, and a catalog name (pg_class) never resolves
    # through the search_path to pg_catalog's; folded to lower case, the table an unquoted name made is the one named
    assert pg_relation(name) == named
    assert PG_SQL['count_documents'].format(collection=pg_relation(name)) == f'SELECT COUNT(*) FROM {named}'


@pytest.mark.parametrize('length', [40, 49, 50, 63])
def test_pg_a_long_collections_index_name_fits_63_characters_and_is_never_the_tables(length):
    name = 'c' * length
    index = vector.hnsw_index_name(name)
    assert len(index) <= 63 and index.lower() != name.lower() and index.endswith('_hnsw')
    if length + len('_embedding_hnsw') <= 63:
        assert index == f'{name}_embedding_hnsw'


def test_pg_vector_literal_round_trips_float32():
    values = np.asarray([0.1, -1e-8, 3.4e38, 1 / 3], dtype='<f4')
    literal = vector._pg_vector(values)
    parsed = np.asarray([float(v) for v in literal.strip('[]').split(',')], dtype='<f4')
    assert parsed.tobytes() == values.tobytes()


def test_libpq_dsn_drops_the_driver():
    assert (
        vector._libpq_dsn('postgresql+psycopg2://u:p@h:1/d?sslmode=require') == 'postgresql://u:p@h:1/d?sslmode=require'
    )
    assert vector._libpq_dsn('postgresql://u@h/d') == 'postgresql://u@h/d'
    assert vector._libpq_dsn('host=h dbname=d') == 'host=h dbname=d'


def test_pg_connect_failure_names_no_dsn(monkeypatch):
    # Straight to the target with libpq's form of its URL, the hosted server's TLS rule added; a failure is the
    # fixed sentence, so nothing of the host, the port, the role or the password reaches the node
    backend = VectorBackend(
        Target(key='k', kind='org', owner_id='o', org_id='o', dialect='postgresql', url=PG_URL),
    )
    seen = {}

    def refuse(dsn=None, **kwargs):
        seen['dsn'], seen['kwargs'] = dsn, kwargs
        raise psycopg2.OperationalError(f'connection to server at "pooler.internal" failed for {dsn}')

    monkeypatch.setattr(psycopg2, 'connect', refuse)
    monkeypatch.setattr(vector, 'pg_connect_args', lambda host: {'sslmode': 'verify-full'} if host else {})
    with pytest.raises(DoorConnectFailure) as failure:
        _call(backend, 'info', collection='docs')
    assert str(failure.value) == 'could not connect to the vector database' == vector.PG_CONNECT_FAILED
    for leak in ('pooler.internal', '6432', 'tenant', 's3cret'):
        assert leak not in str(failure.value)
    assert seen['dsn'] == PG_URL.replace('postgresql+psycopg2://', 'postgresql://')
    assert seen['kwargs']['sslmode'] == 'verify-full' and seen['kwargs']['connect_timeout'] == vector.CONNECT_SECONDS
    backend.close()


def test_a_sqlite_file_that_cannot_be_opened_is_a_connect_failure(tmp_path):
    # A directory is no database file: sqlite3 cannot open it
    backend = VectorBackend(_sqlite_target(tmp_path))
    with pytest.raises(DoorConnectFailure) as failure:
        _call(backend, 'info', collection='docs')
    assert str(failure.value).startswith(vector.SQLITE_OPEN_FAILED)
    assert str(tmp_path) not in str(failure.value)
    backend.close()


def test_score_of_and_distances():
    assert vector.score_of(0.25, 'cosine') == 0.75
    assert vector.score_of(1.0, 'l2') == 0.5
    assert vector.score_of(-3.0, 'ip') == 3.0
    d = vector.distances(np.asarray([[1, 0], [0, 0]], dtype='<f4'), np.asarray([1, 0], dtype='<f4'), 'cosine')
    assert d[0] == 0.0 and math.isnan(d[1])


def test_a_missing_pgvector_says_what_is_missing_and_where_it_is_fixed():
    # The first use at run time names the missing extension, not the server's bare sentence; any other refusal is
    # the server's primary message
    from types import SimpleNamespace

    class PgError(Exception):
        def __init__(self, primary, pgcode):
            super().__init__(primary)
            self.diag = SimpleNamespace(message_primary=primary)
            self.pgcode = pgcode

    words = vector._pg_message(PgError('type "vector" does not exist', '42704'))
    assert words.startswith('type "vector" does not exist: ') and vector.PGVECTOR_MISSING in words
    assert 'CREATE EXTENSION vector' in words
    assert vector._pg_message(PgError('type "other" does not exist', '42704')) == 'type "other" does not exist'
    assert vector._pg_message(PgError('permission denied for table t', '42501')) == 'permission denied for table t'


# ==== Postgres: live, on RR_TEST_PG_DSN with pgvector =========================


def _in_thread(fn):
    """Run ``fn`` on a thread of its own; returns the thread and a box for its result or its exception."""
    box = {}

    def run():
        try:
            box['value'] = fn()
        except BaseException as e:  # noqa: BLE001 - handed back to the test
            box['error'] = e

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, box


def _admin_connect():
    """A plain psycopg2 connection to ``RR_TEST_PG_DSN``, past the door."""
    from sqlalchemy.engine import make_url

    url = make_url(os.environ['RR_TEST_PG_DSN'])
    params = url.translate_connect_args(username='user', database='dbname')
    params.update({key: value for key, value in url.query.items() if isinstance(value, str)})
    return psycopg2.connect(**params)


def _live_backend(collection):
    """A vector backend on the live database: another handle, on its own connection."""
    return VectorBackend(
        Target(
            key=f'live:{collection}',
            kind='org',
            owner_id='org-1',
            org_id='org-1',
            dialect='postgresql',
            url=os.environ['RR_TEST_PG_DSN'],
        )
    )


@pytest.fixture
def live_pgvector():
    """A vector backend on ``RR_TEST_PG_DSN`` with a fresh collection name; skipped without it or without pgvector."""
    if not os.environ.get('RR_TEST_PG_DSN'):
        pytest.skip('Set RR_TEST_PG_DSN to run the vector door against a live PostgreSQL server')
    admin = _admin_connect()
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
        if cur.fetchone() is None:
            admin.close()
            pytest.skip('The live PostgreSQL server has no pgvector extension')
    collection = f'rr_live_{uuid4().hex[:12]}'
    backend = _live_backend(collection)
    try:
        yield backend, admin, collection
    finally:
        backend.close()
        with admin.cursor() as cur:
            cur.execute(f'DROP TABLE IF EXISTS {collection}')
        admin.close()


def _live_seed(backend, collection, count=12, content=None):
    """``count`` objects o00.. of one chunk each, its embedding turning away from [1, 0] as the index grows."""
    _call(backend, 'ensure', collection=collection, dims=2)
    chunks = [
        _chunk(f'o{i:02d}', 0, [1.0, i / 10], content=content or f'c{i}', parent='/p' if i % 2 else None)
        for i in range(count)
    ]
    _call(backend, 'upsert', collection=collection, chunks=chunks)


def _pg_stored(admin):
    def stored(sql):
        with admin.cursor() as cur:
            cur.execute(sql)
            return cur.fetchall() if cur.description else []

    return stored


def _committed(admin, collection):
    """The objectIds another connection sees committed, the setup record left out."""
    return [
        row[0] for row in _pg_stored(admin)(f"SELECT objectId FROM {collection} WHERE objectId <> 'schema' ORDER BY 1")
    ]


def test_live_pgvector_every_read_keeps_its_order_and_its_columns(live_pgvector):
    backend, _, collection = live_pgvector
    _live_seed(backend, collection)
    names = [f'o{i:02d}' for i in range(12)]
    rows = _call(backend, 'get', collection=collection)['rows']
    assert [row['objectId'] for row in rows] == names and set(rows[0]) == ROW_FIELDS
    with_embeddings = _call(backend, 'get', collection=collection, withEmbeddings=True)['rows']
    assert decode_embedding(with_embeddings[3]['embedding']).tolist() == pytest.approx([1.0, 0.3])
    # an exact search, ORDER BY distance: nearest [1, 0] first
    hits = _call(backend, 'search', collection=collection, embedding=encode_embedding([1, 0]), limit=None)['rows']
    assert [hit['objectId'] for hit in hits] == names and hits[0]['score'] == pytest.approx(1.0)
    assert [row['objectId'] for row in _call(backend, 'keyword', collection=collection, text='c1')['rows']] == [
        'o01',
        'o10',
        'o11',
    ]
    listed = _call(backend, 'list', collection=collection)
    assert listed['total'] == 12 and [item['objectId'] for item in listed['items']] == names
    assert listed['items'][1] == {'objectId': 'o01', 'parent': '/p', 'chunks': 1}
    assert _call(backend, 'paths', collection=collection) == {'paths': {'/p': 'o01', '': 'o00'}}
    assert _call(backend, 'render', collection=collection, objectId='o03')['text'] == 'c3'
    assert _call(backend, 'info', collection=collection, count=True) == {
        'exists': True,
        'dims': 2,
        'model': '',
        'metric': 'cosine',
        'setupRows': 1,
        'count': 13,
    }


def test_live_pgvector_writes_marks_and_deletes(live_pgvector):
    backend, admin, collection = live_pgvector
    _live_seed(backend, collection, count=3)
    # a chunk 0 replaces its object; a chunk past it adds to the object
    assert _call(backend, 'upsert', collection=collection, chunks=[_chunk('o01', 0, [0, 1], content='new')]) == {
        'written': 1
    }
    _call(backend, 'upsert', collection=collection, chunks=[_chunk('o01', 1, [0, 1], content='more')])
    assert _call(backend, 'render', collection=collection, objectId='o01')['text'] == 'newmore'
    assert _call(backend, 'set_deleted', collection=collection, objectIds=['o01'], deleted=True) == {'updated': 2}
    assert [r['objectId'] for r in _call(backend, 'get', collection=collection)['rows']] == ['o00', 'o02']
    assert _call(backend, 'list', collection=collection, deleted=True)['items'] == [
        {'objectId': 'o01', 'parent': None, 'chunks': 2}
    ]
    assert _call(backend, 'delete', collection=collection, objectIds=['o01', 'o02']) == {'deleted': 3}
    assert _committed(admin, collection) == ['o00']
    assert _call(backend, 'drop', collection=collection) == {}
    assert _call(backend, 'info', collection=collection)['exists'] is False


def test_live_pgvector_ensure_creates_the_table_its_index_and_the_setup_record(live_pgvector):
    backend, admin, collection = live_pgvector
    stored = _pg_stored(admin)
    reply = _call(
        backend, 'ensure', collection=collection, dims=3, metric='l2', model='m', index={'m': 8, 'efConstruction': 40}
    )
    assert reply == {'created': True, 'dims': 3, 'metric': 'l2', 'model': 'm'}
    [(indexdef,)] = stored(
        f"SELECT indexdef FROM pg_indexes WHERE tablename = '{collection}' AND indexname LIKE '%hnsw'"
    )
    assert 'vector_l2_ops' in indexdef and "m='8'" in indexdef and "ef_construction='40'" in indexdef
    assert stored(f'SELECT objectId, chunkId, isDeleted, vectorSize, modelName FROM {collection}') == [
        ('schema', 0, True, 3, 'm')
    ]
    # Another handle reads the metric from the index, and ensures the collection as it is
    other = _live_backend(collection)
    try:
        assert _call(other, 'info', collection=collection) == {
            'exists': True,
            'dims': 3,
            'model': 'm',
            'metric': 'l2',
            'setupRows': 1,
        }
        assert _call(other, 'ensure', collection=collection, dims=3, model='m', metric='cosine') == {
            'created': False,
            'dims': 3,
            'metric': 'l2',
            'model': 'm',
        }
        with pytest.raises(DoorRefusal, match='3 dimensions, not 4'):
            _call(other, 'ensure', collection=collection, dims=4, model='m')
    finally:
        other.close()


def test_live_pgvector_a_wide_collection_has_no_index_and_searches_by_the_ensured_metric(live_pgvector):
    backend, admin, collection = live_pgvector
    dims = vector.HNSW_MAX_DIMS + 1
    _call(backend, 'ensure', collection=collection, dims=dims, metric='l2')
    assert _pg_stored(admin)(f"SELECT COUNT(*) FROM pg_indexes WHERE tablename = '{collection}'") == [(1,)]
    _call(backend, 'upsert', collection=collection, chunks=[_chunk('a', 0, [3.0] + [0.0] * (dims - 1))])
    (row,) = _call(backend, 'search', collection=collection, embedding=encode_embedding([0.0] * dims))['rows']
    assert row['score'] == pytest.approx(0.25)


def test_live_pgvector_search_filters_scores_and_retries_exactly(live_pgvector):
    backend, _, collection = live_pgvector
    _live_seed(backend, collection)
    query = encode_embedding([1, 0])
    hits = _call(backend, 'search', collection=collection, embedding=query, limit=3)['rows']
    assert [hit['objectId'] for hit in hits] == ['o00', 'o01', 'o02'] and set(hits[0]) == ROW_FIELDS | {
        'distance',
        'score',
    }
    filtered = _call(
        backend,
        'search',
        collection=collection,
        embedding=query,
        limit=2,
        filter=_filter(parent='/p'),
        exactRetryBelow=0.5,
    )['rows']
    assert [hit['objectId'] for hit in filtered] == ['o01', 'o03']
    (nearest,) = _call(backend, 'search', collection=collection, embedding=query, limit=1, metric='l2', efSearch=10)[
        'rows'
    ]
    assert nearest['objectId'] == 'o00' and nearest['distance'] == 0.0 and nearest['score'] == 1.0
    assert _call(backend, 'search', collection=collection, embedding=query, minScore=0.9999)['rows'][0]['objectId'] == (
        'o00'
    )


def test_live_pgvector_the_pragma_rule_is_the_guards_and_holds_on_postgres_too(live_pgvector):
    # A collection moves between OSS and SaaS unchanged: the same names are refused on Postgres, by the guard's own
    # authorizer (pragma_table_info is a pragma the guard allows); one a node made before the door is still ensured
    backend, admin, collection = live_pgvector
    stored = _pg_stored(admin)
    with pytest.raises(DoorRefusal, match='SQLite pragma function'):
        _call(backend, 'ensure', collection='pragma_stats', dims=3)
    assert stored("SELECT to_regclass('public.pragma_stats') IS NULL") == [(True,)]
    try:
        assert _call(backend, 'ensure', collection='pragma_table_info', dims=3)['created'] is True
        other = _live_backend(collection)
        try:
            # made past the door, with a setup record: ensured as it is
            stored('CREATE TABLE pragma_stats (LIKE pragma_table_info INCLUDING ALL)')
            stored("INSERT INTO pragma_stats SELECT * FROM pragma_table_info WHERE objectId = 'schema'")
            assert _call(other, 'ensure', collection='pragma_stats', dims=3)['created'] is False
        finally:
            other.close()
    finally:
        stored('DROP TABLE IF EXISTS pragma_stats')
        stored('DROP TABLE IF EXISTS pragma_table_info')


def test_live_pgvector_a_table_not_shaped_like_a_collection_is_not_dropped(live_pgvector):
    backend, admin, collection = live_pgvector
    stored = _pg_stored(admin)
    stored(f'CREATE TABLE {collection} (id bigserial PRIMARY KEY, total real)')
    with pytest.raises(DoorRefusal, match=r'it has no content, objectId, .*embedding columns'):
        _call(backend, 'drop', collection=collection)
    assert stored(f"SELECT to_regclass('{collection}') IS NOT NULL") == [(True,)]


def test_live_pgvector_a_refused_statement_names_no_statement(live_pgvector):
    backend, admin, collection = live_pgvector
    _live_seed(backend, collection, count=1)
    _pg_stored(admin)(f'ALTER TABLE {collection} RENAME COLUMN parent TO parent_gone')
    with pytest.raises(DoorQueryFailure) as failure:
        _call(backend, 'paths', collection=collection, parent='/secret/value')
    assert failure.value.kind == KIND_QUERY
    assert 'SELECT' not in str(failure.value) and '/secret/value' not in str(failure.value)
    # the handle goes on
    assert _call(backend, 'info', collection=collection)['exists'] is True


def test_live_pgvector_a_transaction_commits_its_slices_together_or_rolls_them_back(live_pgvector):
    backend, admin, collection = live_pgvector
    _call(backend, 'ensure', collection=collection, dims=2)
    assert _call(backend, 'begin') == {'inTransaction': True} and backend.in_transaction is True
    _call(backend, 'upsert', collection=collection, chunks=[_chunk('a', 0, [1, 0])])
    # the door's own refusal undoes that slice alone
    with pytest.raises(DoorRefusal, match='vector size'):
        _call(backend, 'upsert', collection=collection, chunks=[_chunk('b', 0, [1, 0, 0])])
    _call(backend, 'upsert', collection=collection, chunks=[_chunk('c', 0, [0, 1])])
    assert _committed(admin, collection) == []
    assert _ids(_call(backend, 'get', collection=collection)['rows']) == [('a', 0), ('c', 0)]
    with pytest.raises(DoorRefusal, match='already open'):
        _call(backend, 'begin')
    assert _call(backend, 'commit') == {'inTransaction': False} and backend.in_transaction is False
    assert _committed(admin, collection) == ['a', 'c']
    _call(backend, 'begin')
    _call(backend, 'upsert', collection=collection, chunks=[_chunk('d', 0, [1, 0])])
    assert _call(backend, 'rollback') == {'inTransaction': False}
    assert _committed(admin, collection) == ['a', 'c']
    for op in ('commit', 'rollback'):
        with pytest.raises(DoorQueryFailure) as failure:
            _call(backend, op)
        assert failure.value.kind == KIND_NO_TRANSACTION


def test_live_pgvector_a_database_failure_in_a_transaction_aborts_it(live_pgvector, monkeypatch):
    backend, admin, collection = live_pgvector
    _call(backend, 'ensure', collection=collection, dims=2)
    _call(backend, 'begin')
    _call(backend, 'upsert', collection=collection, chunks=[_chunk('a', 0, [1, 0])])
    broken = 'SELECT * FROM {collection} WHERE no_such_column = 1 {where_clause} LIMIT %s OFFSET %s'
    monkeypatch.setitem(vector.PG_SQL, 'get_documents', broken)
    with pytest.raises(DoorQueryFailure) as failure:
        _call(backend, 'get', collection=collection, filter=_filter(isDeleted=True))
    assert failure.value.kind == KIND_QUERY and 'begin again' in str(failure.value)
    monkeypatch.undo()
    with pytest.raises(DoorQueryFailure) as failure:
        _call(backend, 'get', collection=collection)
    assert failure.value.kind == KIND_ABORTED
    with pytest.raises(DoorQueryFailure) as failure:
        _call(backend, 'commit')
    assert failure.value.kind == KIND_ABORTED_COMMIT
    assert _committed(admin, collection) == [] and backend.in_transaction is False
    # the handle goes on outside a transaction
    _call(backend, 'upsert', collection=collection, chunks=[_chunk('b', 0, [1, 0])])
    assert _committed(admin, collection) == ['b']


def test_live_pgvector_a_lost_connection_in_a_transaction_is_lost_and_the_next_operation_reconnects(live_pgvector):
    backend, admin, collection = live_pgvector
    _call(backend, 'ensure', collection=collection, dims=2)
    _call(backend, 'begin')
    _call(backend, 'upsert', collection=collection, chunks=[_chunk('a', 0, [1, 0])])
    pid = backend._conn.get_backend_pid()
    _pg_stored(admin)(f'SELECT pg_terminate_backend({pid})')
    with pytest.raises(DoorQueryFailure) as failure:
        _call(backend, 'get', collection=collection)
    assert failure.value.kind == KIND_LOST and backend.in_transaction is False
    assert _committed(admin, collection) == []
    _call(backend, 'upsert', collection=collection, chunks=[_chunk('b', 0, [1, 0])])
    assert _committed(admin, collection) == ['b']


def test_live_pgvector_a_statement_past_the_time_limit_is_a_timeout(live_pgvector, monkeypatch):
    # Another connection holds the table's lock, so the read waits until statement_timeout ends it: 'timeout' in
    # words that name the limit; inside the handle's transaction it is 'aborted', as any failed statement there
    backend, _, collection = live_pgvector
    _live_seed(backend, collection, count=2)
    monkeypatch.setattr(vector, 'OPERATION_SECONDS', 0.5)
    locker = _admin_connect()
    try:
        with locker.cursor() as cur:
            cur.execute(f'LOCK TABLE {collection} IN ACCESS EXCLUSIVE MODE')
        started = time.monotonic()
        with pytest.raises(DoorQueryFailure) as failure:
            _call(backend, 'get', collection=collection)
        assert failure.value.kind == KIND_TIMEOUT and '0.5 seconds' in str(failure.value)
        assert time.monotonic() - started < 5
        _call(backend, 'begin')
        with pytest.raises(DoorQueryFailure) as failure:
            _call(backend, 'get', collection=collection)
        assert failure.value.kind == KIND_ABORTED and '0.5 seconds' in str(failure.value)
        _call(backend, 'rollback')
    finally:
        locker.rollback()
        locker.close()
    # The lock gone, the same handle reads again
    assert len(_call(backend, 'get', collection=collection)['rows']) == 2


def test_live_pgvector_cancel_from_another_thread_stops_a_blocked_read_as_a_timeout(live_pgvector):
    backend, admin, collection = live_pgvector
    _live_seed(backend, collection, count=2)
    locker = _admin_connect()
    try:
        with locker.cursor() as cur:
            cur.execute(f'LOCK TABLE {collection} IN ACCESS EXCLUSIVE MODE')
        thread, box = _in_thread(lambda: _call(backend, 'get', collection=collection))
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            waiting = _pg_stored(admin)(
                "SELECT COUNT(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND query LIKE '%ORDER BY objectId%'"
            )
            if waiting[0][0]:
                break
            time.sleep(0.05)
        backend.cancel()
        thread.join(10)
        assert not thread.is_alive()
        assert isinstance(box.get('error'), DoorQueryFailure) and box['error'].kind == KIND_TIMEOUT
    finally:
        locker.rollback()
        locker.close()
    assert len(_call(backend, 'get', collection=collection)['rows']) == 2


def test_live_pgvector_a_result_over_the_reply_limit_is_refused_as_overflow(live_pgvector):
    backend, _, collection = live_pgvector
    _call(backend, 'ensure', collection=collection, dims=2)
    big = 'x' * (MAX_REPLY_BYTES * 3 // 10)
    for i in range(4):
        _call(backend, 'upsert', collection=collection, chunks=[_chunk('a', i, [1, 0], content=big)])
    with pytest.raises(DoorQueryFailure) as failure:
        _call(backend, 'get', collection=collection)
    assert failure.value.kind == KIND_OVERFLOW and str(MAX_REPLY_BYTES) in str(failure.value)
    assert len(_call(backend, 'get', collection=collection, limit=3)['rows']) == 3
    assert _call(backend, 'render', collection=collection, objectId='a')['total'] == len(big) * 4


# ==== Postgres, live: render's text and version ===============================


def test_live_pgvector_render_joins_the_stored_chunks_in_chunk_order(live_pgvector):
    backend, _, collection = live_pgvector
    _check_rendered_text(backend, collection)


def test_live_pgvector_render_version_stays_across_the_pages_of_an_unchanged_object(live_pgvector):
    backend, admin, collection = live_pgvector
    _version_seed(backend, collection)
    _check_version_stays(backend, collection, _pg_stored(admin))


@pytest.mark.parametrize('change', list(VERSION_CHANGES))
def test_live_pgvector_render_version_changes_and_a_later_page_is_refused(live_pgvector, change):
    backend, admin, collection = live_pgvector
    _version_seed(backend, collection)
    _check_version_changes(backend, collection, _pg_stored(admin), change)


def test_live_pgvector_render_sees_a_replace_that_commits_after_a_later_append(live_pgvector):
    # On PostgreSQL an id is taken at INSERT, not at COMMIT. Writer A (a second backend) begins, replaces object a
    # and holds the transaction open; writer B (a third) appends to a and commits, taking higher ids. The reader reads
    # page one, then A commits, and the reader asks for page two with page one's version
    backend, admin, collection = live_pgvector
    _version_seed(backend, collection)
    a, b = _live_backend(collection), _live_backend(collection)
    try:
        _call(a, 'begin')
        _call(
            a,
            'upsert',
            collection=collection,
            chunks=[_chunk('a', i, [1, 0], content=t) for i, t in enumerate(['uvw', 'XYZ', 'rst'])],
        )
        _append(b, collection)
        first = _page(backend, collection, 0)
        before = _call(backend, 'render', collection=collection, objectId='a')
        assert first['text'] == 'abc' and before['text'] == 'abcdefghijkl' and before['version'] == first['version']
        _call(a, 'commit')
        _refused_as_changed(backend, collection, 3, first['version'])
        after = _call(backend, 'render', collection=collection, objectId='a')
        assert after['text'] == 'uvwXYZrstjkl' and after['version'] == _stored_version(_pg_stored(admin), collection)
        assert after['version'] != first['version']
    finally:
        a.close()
        b.close()


def test_live_pgvector_render_sees_four_writers_that_leave_one_highest_id_count_and_id_sum(live_pgvector):
    # Four writers, each on its own connection; ids are taken at INSERT and committed out of order. A takes one id
    # for chunk 1 and holds its transaction open; B writes chunks 0 and 1 and commits; C replaces B's rows with chunk
    # 0 and holds its transaction open; D appends chunk 2 and commits. Page one sees B's and D's rows; once A and C
    # commit, page two sees A's, C's and D's: of one highest id, count and id sum, and of other text
    backend, admin, collection = live_pgvector
    stored = _pg_stored(admin)
    _call(backend, 'ensure', collection=collection, dims=2)
    writers = a, b, c, d = [_live_backend(collection) for _ in range(4)]
    try:
        _call(a, 'begin')
        _call(a, 'upsert', collection=collection, chunks=[_chunk('a', 1, [1, 0], content='XYZ')])
        _call(
            b,
            'upsert',
            collection=collection,
            chunks=[_chunk('a', 0, [1, 0], content='abc'), _chunk('a', 1, [1, 0], content='def')],
        )
        _call(c, 'begin')
        _call(c, 'upsert', collection=collection, chunks=[_chunk('a', 0, [1, 0], content='uvw')])
        _call(d, 'upsert', collection=collection, chunks=[_chunk('a', 2, [1, 0], content='ghi')])
        before = _stored_rows(stored, collection)
        first = _page(backend, collection, 0)
        assert first['text'] == 'abc'
        assert _call(backend, 'render', collection=collection, objectId='a')['text'] == 'abcdefghi'
        _call(a, 'commit')
        _call(c, 'commit')
        after = _stored_rows(stored, collection)
        assert _old_version(before) == _old_version(after) and sorted(before) != sorted(after)
        _refused_as_changed(backend, collection, 3, first['version'])
        assert first['version'] == _version_of(before)
        again, pages = _read_with_version(backend, collection)
        assert again != first['version'] and again == _version_of(after) and ''.join(pages) == 'uvwXYZghi'
    finally:
        for writer in writers:
            writer.close()


def test_live_pgvector_render_tells_apart_two_row_sets_of_one_highest_id_count_and_id_sum(live_pgvector):
    backend, admin, collection = live_pgvector
    _check_equal_triple_row_sets_change_the_version(backend, collection, _pg_stored(admin))


def test_live_pgvector_render_version_changes_when_a_chunk_is_edited_in_place_between_pages(live_pgvector):
    backend, admin, collection = live_pgvector
    _version_seed(backend, collection)
    _check_in_place_edit_changes_the_version(backend, collection, _pg_stored(admin))


def test_live_pgvector_render_version_changes_when_two_rows_swap_their_content(live_pgvector):
    backend, admin, collection = live_pgvector
    _version_seed(backend, collection)
    _check_swapped_content_changes_the_version(backend, collection, _pg_stored(admin))


def test_live_pgvector_render_version_changes_when_two_rows_swap_their_chunk_ids(live_pgvector):
    backend, admin, collection = live_pgvector
    _version_seed(backend, collection)
    _check_swapped_chunk_ids_change_the_version(backend, collection, _pg_stored(admin))


def test_live_pgvector_render_version_changes_when_the_collection_is_made_again_with_other_content(live_pgvector):
    backend, admin, collection = live_pgvector
    _version_seed(backend, collection)
    _check_recreate_with_other_content_changes_the_version(backend, collection, _pg_stored(admin))


def test_live_pgvector_render_version_stays_when_the_collection_is_made_again_with_the_same_content(live_pgvector):
    backend, admin, collection = live_pgvector
    _version_seed(backend, collection)
    _check_recreate_with_the_same_content_keeps_the_version(backend, collection, _pg_stored(admin))


def test_live_pgvector_render_reads_rows_whose_ids_are_near_2_to_the_62(live_pgvector):
    backend, admin, collection = live_pgvector
    _call(backend, 'ensure', collection=collection, dims=2)
    big = 2**62
    rows = [(big, 0, 'abc'), (big + 1, 1, 'def')]
    _insert_rows(_pg_stored(admin), collection, rows)
    body = _call(backend, 'render', collection=collection, objectId='a')
    assert body['text'] == 'abcdef' and body['version'] == _version_of(rows)


def test_live_pgvector_render_refuses_a_version_that_is_not_the_objects(live_pgvector):
    backend, admin, collection = live_pgvector
    _version_seed(backend, collection)
    _check_version_mismatch_refused(backend, collection, _pg_stored(admin))


def test_live_pgvector_render_refuses_a_malformed_version_as_a_bad_argument(live_pgvector):
    backend, _, collection = live_pgvector
    _version_seed(backend, collection)
    for version in MALFORMED_VERSIONS:
        _check_version_malformed_refused(backend, collection, version)


def test_live_pgvector_render_without_a_version_answers_as_before_with_the_version_added(live_pgvector):
    backend, admin, collection = live_pgvector
    _version_seed(backend, collection)
    _check_no_version_is_todays_reply(backend, collection, _pg_stored(admin))


# ==== Live: ranked hybrid search and the parents filter =============================

#: A question near [1, 0, 0] that names one word, 'invoice'. The four rows: one holds the word and lies near, one
#: holds it and lies opposite, one lies near without it, one does neither
_HYBRID_ROWS = [
    ('both', [1.0, 0.1, 0.0], 'Extract the totals from an invoice', '@org'),
    ('exact', [-1.0, 0.0, 0.2], 'invoice.parse reads one invoice', '@public'),
    ('close', [1.0, 0.2, 0.0], 'Pull the amounts out of billing paperwork', '@org'),
    ('neither', [-1.0, 0.0, 0.0], 'Resize a photo', '@org'),
]


def _hybrid_seed(backend, collection, rows=_HYBRID_ROWS):
    _call(backend, 'ensure', collection=collection, dims=3, keywords=True)
    chunks = [_chunk(name, 0, embedding, content=content, parent=parent) for name, embedding, content, parent in rows]
    _call(backend, 'upsert', collection=collection, chunks=chunks)


def _hybrid(backend, collection, **args):
    return _call(
        backend, 'hybrid', collection=collection, text='invoice totals', embedding=encode_embedding([1, 0, 0]), **args
    )['rows']


def test_live_pgvector_hybrid_merges_an_exact_keyword_hit_and_a_close_meaning_hit(live_pgvector):
    backend, _, collection = live_pgvector
    _hybrid_seed(backend, collection)

    rows = _hybrid(backend, collection)

    by_id = {row['objectId']: row for row in rows}
    # The row on both lists leads; the keyword-only and meaning-only hits both make the list; a row on neither does not
    assert rows[0]['objectId'] == 'both' and set(by_id) == {'both', 'exact', 'close'}
    assert by_id['exact']['keywordRank'] is not None and by_id['exact']['meaningRank'] is None
    assert by_id['close']['keywordRank'] is None and by_id['close']['meaningRank'] is not None
    assert by_id['both']['keywordRank'] is not None and by_id['both']['meaningRank'] is not None
    assert [row['score'] for row in rows] == sorted((row['score'] for row in rows), reverse=True)
    # A meaning hit carries the similarity score a search gives it (cosine 1 - distance); a keyword-only hit none
    assert by_id['exact']['meaningScore'] is None
    for name in ('both', 'close'):
        near = np.array(dict((row[0], row[1]) for row in _HYBRID_ROWS)[name])
        assert by_id[name]['meaningScore'] == pytest.approx(near[0] / np.linalg.norm(near), abs=1e-6)
    # Each hit is the whole stored row, the keyword column never among its fields
    assert set(rows[0]) == ROW_FIELDS | {'score', 'keywordRank', 'meaningRank', 'meaningScore'}


#: The hybrid statement before rankings could be named (``7edcbd533``): every pipeline's hybrid search ran it.
_HYBRID_SEARCH_BEFORE_RANKINGS = (
    "WITH q AS (SELECT pg_catalog.replace(pg_catalog.plainto_tsquery('pg_catalog.english'::pg_catalog.regconfig, "
    "%s)::pg_catalog.text, ' & ', ' | ')::pg_catalog.tsquery AS query), "
    'keyword AS (SELECT id, pg_catalog.row_number() OVER '
    '(ORDER BY pg_catalog.ts_rank_cd(keywords, q.query) DESC, id) AS rank '
    'FROM {collection}, q WHERE (keywords OPERATOR(pg_catalog.@@) q.query) {and_filter} ORDER BY rank LIMIT %s), '
    'meaning AS (SELECT id, distance, pg_catalog.row_number() OVER (ORDER BY distance, id) AS rank '
    'FROM (SELECT id, embedding {similarity_operator} %s AS distance FROM {collection} {where_clause} '
    'ORDER BY distance LIMIT %s) AS nearest WHERE {keep}), '
    'fused AS (SELECT COALESCE(keyword.id, meaning.id) AS hit, keyword.rank AS keyword_rank, '
    'meaning.rank AS meaning_rank, meaning.distance AS meaning_distance, '
    'COALESCE(1::pg_catalog.float8 OPERATOR(pg_catalog./) '
    '({k}::pg_catalog.float8 OPERATOR(pg_catalog.+) keyword.rank), 0) OPERATOR(pg_catalog.+) '
    'COALESCE(1::pg_catalog.float8 OPERATOR(pg_catalog./) '
    '({k}::pg_catalog.float8 OPERATOR(pg_catalog.+) meaning.rank), 0) AS fused '
    'FROM keyword FULL JOIN meaning ON (keyword.id OPERATOR(pg_catalog.=) meaning.id)) '
    'SELECT found.*, fused.fused, fused.keyword_rank, fused.meaning_rank, fused.meaning_distance '
    'FROM fused JOIN {collection} AS found ON (found.id OPERATOR(pg_catalog.=) fused.hit) '
    'ORDER BY fused.fused DESC, found.id LIMIT %s'
)

#: MCP search's ranking as climber A wrote it (``931634136``): the statement and the parts it put in.
_HYBRID_SEARCH_CLIMBER_A = _HYBRID_SEARCH_BEFORE_RANKINGS.replace(
    'ts_rank_cd(keywords, q.query)', 'ts_rank_cd(keywords, q.query, {normalization})'
).replace(
    'COALESCE(1::pg_catalog.float8 OPERATOR(pg_catalog./) (',
    'COALESCE({keyword_weight}::pg_catalog.float8 OPERATOR(pg_catalog./) (',
    1,
)
_CLIMBER_A_PARTS = {'k': 5, 'keyword_weight': repr(float(0.6)), 'normalization': 1}

#: Rows on which the two rankings disagree, for the question 'invoice totals' near [1, 0, 0]. 'words' holds both words
#: and lies opposite (keyword list only); 'near' lies nearest without them (meaning list only); 'long' holds the words
#: many times in a long text and lies opposite; 'also' holds one word and lies close.
_RANKING_ROWS = [
    ('words', [-1.0, 0.0, 0.0], 'invoice totals', '@org'),
    ('near', [1.0, 0.0, 0.0], 'Pull the amounts out of billing paperwork', '@org'),
    (
        'long',
        [-1.0, 0.1, 0.0],
        ' '.join(['invoice totals and'] + ['quarterly ledger notes'] * 40 + ['invoice'] * 6),
        '@org',
    ),
    ('also', [1.0, 0.4, 0.0], 'Sum the totals of a spreadsheet column', '@org'),
]


def _record_statements(monkeypatch):
    """Every statement the Postgres store reads rows with, in order."""
    seen = []
    rows = vector.VectorBackend._rows

    def record(self, cur, statement, *rest, **named):
        seen.append(statement)
        return rows(self, cur, statement, *rest, **named)

    monkeypatch.setattr(vector.VectorBackend, '_rows', record)
    return seen


def test_live_pgvector_hybrid_by_default_runs_the_statement_it_ran_before_rankings_and_answers_the_same(
    live_pgvector, monkeypatch
):
    backend, _, collection = live_pgvector
    _hybrid_seed(backend, collection, _RANKING_ROWS)
    seen = _record_statements(monkeypatch)

    default = _hybrid(backend, collection)
    standard = _hybrid(backend, collection, ranking='standard')
    unnamed = _hybrid(backend, collection, ranking=None)
    monkeypatch.setitem(vector.PG_SQL, 'hybrid_search', _HYBRID_SEARCH_BEFORE_RANKINGS)
    before = _hybrid(backend, collection)

    # The same SQL, byte for byte, and the same rows in the same order with the same scores and ranks
    assert len(seen) == 4 and seen[0] == seen[1] == seen[2] == seen[3]
    assert 'ts_rank_cd(keywords, q.query) DESC' in seen[0] and 'COALESCE(1::pg_catalog.float8' in seen[0]
    assert default == standard == unnamed == before
    # The long row's many matches put it first on the keyword list, and level with the nearest row (id breaks it)
    assert [(row['objectId'], row['keywordRank'], row['meaningRank']) for row in default] == [
        ('also', 3, 2),
        ('near', None, 1),
        ('long', 1, None),
        ('words', 2, None),
    ]
    # Reciprocal rank fusion at 60, both lists weighed the same
    for row in default:
        expected = sum(1 / (60 + rank) for rank in (row['keywordRank'], row['meaningRank']) if rank is not None)
        assert row['score'] == pytest.approx(expected, abs=1e-12)


def test_live_pgvector_hybrid_named_catalog_runs_climber_as_ranking(live_pgvector, monkeypatch):
    backend, admin, collection = live_pgvector
    _hybrid_seed(backend, collection, _RANKING_ROWS)
    seen = _record_statements(monkeypatch)

    catalog = _hybrid(backend, collection, ranking='catalog')
    standard = _hybrid(backend, collection)
    monkeypatch.setitem(vector.PG_SQL, 'hybrid_search', _HYBRID_SEARCH_CLIMBER_A)
    monkeypatch.setitem(vector.HYBRID_RANKINGS, 'catalog', _CLIMBER_A_PARTS)
    climber_a = _hybrid(backend, collection, ranking='catalog')

    # The statement climber A ran, byte for byte, and its answer
    assert seen[0] == seen[2] and catalog == climber_a
    assert 'ts_rank_cd(keywords, q.query, 1) DESC' in seen[0] and 'COALESCE(0.6::pg_catalog.float8' in seen[0]
    # The keyword list ranks by length (ts_rank_cd normalization 1); the merge weighs a keyword rank 0.6, at 5
    with admin.cursor() as cur:
        cur.execute(
            f'SELECT objectId FROM {collection} '  # noqa: S608
            "WHERE keywords @@ to_tsquery('english', 'invoice | totals') "
            "ORDER BY ts_rank_cd(keywords, to_tsquery('english', 'invoice | totals'), 1) DESC, id"
        )
        by_length = [row[0] for row in cur.fetchall()]
    assert [row['objectId'] for row in sorted(catalog, key=lambda row: row['keywordRank'] or 99)][
        : len(by_length)
    ] == by_length
    for row in catalog:
        expected = (0.6 / (5 + row['keywordRank']) if row['keywordRank'] else 0) + (
            1 / (5 + row['meaningRank']) if row['meaningRank'] else 0
        )
        assert row['score'] == pytest.approx(expected, abs=1e-12)
    # On these rows the two rankings disagree: by length the short exact row passes the long one on the keyword
    # list, and a keyword-only hit falls behind the nearest row
    assert [(row['objectId'], row['keywordRank'], row['meaningRank']) for row in catalog] == [
        ('also', 3, 2),
        ('near', None, 1),
        ('words', 1, None),
        ('long', 2, None),
    ]
    assert [row['objectId'] for row in standard] == ['also', 'near', 'long', 'words']


def test_hybrid_refuses_a_ranking_it_does_not_know(live_pgvector):
    backend, _, collection = live_pgvector
    _hybrid_seed(backend, collection)

    for ranking in ('bm25', 5, ['catalog']):
        with pytest.raises(ValueError, match='ranking must be one of standard, catalog'):
            _hybrid(backend, collection, ranking=ranking)


def test_live_pgvector_a_parents_filter_reads_only_rows_under_those_parents(live_pgvector):
    backend, _, collection = live_pgvector
    # The nearest row, holding the word, under a parent outside the list
    _hybrid_seed(backend, collection, _HYBRID_ROWS + [('private', [1.0, 0.0, 0.0], 'invoice totals', '=user/u1')])
    shown = _filter(parents=['@org', '@public'])

    assert 'private' in {row['objectId'] for row in _hybrid(backend, collection)}
    assert {row['objectId'] for row in _hybrid(backend, collection, filter=shown)} == {'both', 'exact', 'close'}
    near = _call(backend, 'search', collection=collection, embedding=encode_embedding([1, 0, 0]), filter=shown)
    assert {row['objectId'] for row in near['rows']} == {'both', 'close'}
    assert {row['objectId'] for row in _call(backend, 'get', collection=collection, filter=shown)['rows']} == {
        'both',
        'exact',
        'close',
        'neither',
    }
    # No parents: nothing
    assert _hybrid(backend, collection, filter=_filter(parents=[])) == []


def test_live_pgvector_a_collection_made_without_keywords_is_unchanged_and_refuses_hybrid(live_pgvector):
    backend, admin, collection = live_pgvector
    _live_seed(backend, collection, count=2)

    with admin.cursor() as cur:
        cur.execute(vector.PG_SQL['collection_columns'], (pg_relation(collection),))
        assert sorted(row[0] for row in cur.fetchall()) == sorted(name.lower() for name in vector.COLLECTION_COLUMNS)
    with pytest.raises(DoorRefusal, match='made without a keyword index'):
        _call(backend, 'hybrid', collection=collection, text='c1', embedding=encode_embedding([1, 0]))
    # Asking for keywords never rebuilds it
    with pytest.raises(DoorRefusal, match='made without a keyword index'):
        _call(backend, 'ensure', collection=collection, dims=2, keywords=True)
    assert [row['objectId'] for row in _call(backend, 'keyword', collection=collection, text='c1')['rows']] == ['o01']
