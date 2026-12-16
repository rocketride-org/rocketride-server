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
Tests for ai.egress.doors.vector: the vector door's backend (R7).

The SQLite backend runs for real on a file under ``tmp_path``. The Postgres
backend runs against a recording fake connection: what is checked is the SQL
it sends, against ``rocketride_vector.py``'s own statements (C10), and how it
maps the driver's failures. The SQL cases of the nodes' live suites
(``test_vector_store_writes_live.py``, ``test_vector_store_listing_live.py``,
``test_pgvector_search_live.py``), which no longer run against
rocketride_vector, are here: their behaviour on the SQLite backend, their
statements and control flow on the Postgres one.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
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
from ai.egress.doors import graph, vector
from ai.egress.doors.backend import (
    KIND_BUSY,
    KIND_OVERFLOW,
    KIND_QUERY,
    KIND_TIMEOUT,
    KIND_ABORTED,
    KIND_ABORTED_COMMIT,
    KIND_LOST,
    KIND_NO_TRANSACTION,
    KIND_NOT_COMMITTED,
    MAX_ROWS,
    DoorConnectFailure,
    DoorMemoryFailure,
    DoorQueryFailure,
    DoorRefusal,
    Target,
)
from ai.egress.doors.pg_gate import waited_words
from ai.egress.doors.vector import PG_SQL, VectorBackend, decode_embedding, encode_embedding, pg_relation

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


@pytest.fixture(autouse=True)
def _fresh_setup_cache():
    vector.SETUPS.clear()
    yield
    vector.SETUPS.clear()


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


def test_pg_a_table_not_shaped_like_a_collection_is_not_dropped(pg):
    pg.answers['pg_attribute'] = [('id',), ('total',)]
    with pytest.raises(DoorRefusal, match=r'it has no content, objectId, .*embedding columns'):
        _call(pg, 'drop', collection='orders')
    assert not any(sql.startswith('DROP TABLE') for sql, _ in pg.conns[0].statements())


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
    backend._store.connection().set_trace_callback(statements.append)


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
    vector.SETUPS.clear()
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
    monkeypatch.setattr(vector, 'MAX_RESULT_BYTES', 1000)
    assert len(_call(lite, 'get', collection='docs')['rows']) == 1
    with pytest.raises(DoorQueryFailure) as failure:
        _call(lite, 'get', collection='docs', withEmbeddings=True)
    assert failure.value.kind == KIND_OVERFLOW


class _CountingCursor:
    """A sqlite3 cursor that counts the rows it hands to the reader."""

    def __init__(self, cursor, seen):
        self._cursor = cursor
        self._seen = seen

    def __getattr__(self, name):
        return getattr(self._cursor, name)

    def fetchone(self):
        row = self._cursor.fetchone()
        if row is not None:
            self._seen.append(row)
        return row

    def fetchmany(self, size=1):
        rows = self._cursor.fetchmany(size)
        self._seen.extend(rows)
        return rows

    def fetchall(self):
        rows = self._cursor.fetchall()
        self._seen.extend(rows)
        return rows


class _CountingConnection:
    """The store's sqlite3 connection, its cursors counting what they read."""

    def __init__(self, conn, seen):
        self._conn = conn
        self._seen = seen

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def cursor(self):
        return _CountingCursor(self._conn.cursor(), self._seen)


def test_a_sqlite_read_stops_at_the_row_that_passes_the_byte_cap(lite, monkeypatch):
    # Failing first: records() read every row with fetchall before the cap was checked. Now each row is counted as it
    # arrives, and the row past the cap is the last one read
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(
        lite, 'upsert', collection='docs', chunks=[_chunk(f'o{i:02d}', 0, [1, 0], content='x' * 100) for i in range(50)]
    )
    rows = _call(lite, 'get', collection='docs', limit=None)['rows']
    sizes = [len(json.dumps(row, default=str, separators=(',', ':')).encode('utf-8')) + 1 for row in rows]
    monkeypatch.setattr(vector, 'MAX_RESULT_BYTES', 2 + sum(sizes[:3]) - 1)

    seen = []
    lite._store._conn = _CountingConnection(lite._store.connection(), seen)
    with pytest.raises(DoorQueryFailure) as failure:
        _call(lite, 'get', collection='docs', limit=None)
    assert failure.value.kind == KIND_OVERFLOW
    assert len([row for row in seen if len(row) > 2]) == 3


def test_a_sqlite_read_stops_at_the_row_past_the_row_cap(lite, monkeypatch):
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(lite, 'upsert', collection='docs', chunks=[_chunk(f'o{i:02d}', 0, [1, 0]) for i in range(10)])
    monkeypatch.setattr(vector, 'MAX_ROWS', 3)
    seen = []
    lite._store._conn = _CountingConnection(lite._store.connection(), seen)
    with pytest.raises(DoorQueryFailure) as failure:
        _call(lite, 'keyword', collection='docs', text='', limit=None)
    assert failure.value.kind == KIND_OVERFLOW
    assert len([row for row in seen if len(row) > 2]) == 4


def test_a_result_over_the_byte_cap_is_an_overflow(lite, monkeypatch):
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0], content='x' * 500)])
    monkeypatch.setattr(vector, 'MAX_RESULT_BYTES', 200)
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


def _render_rows(seen):
    """The render_page rows the reader took (seven columns; the existence check's row has one)."""
    return [row for row in seen if len(row) == 7]


def test_render_reads_only_the_chunks_its_page_covers(lite, monkeypatch):
    # Failing first: render read every chunk of the object (fetchall) and joined them before slicing one page. Now a
    # page reads its own chunks as they arrive and stops at the one that fills it: 200 chunks of 5 characters,
    # a page of 12 from the start reads 3, a page of 7 from 500 reads chunks 100 and 101
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', i, [1, 0], content='abcde') for i in range(200)])
    seen = []
    lite._store._conn = _CountingConnection(lite._store.connection(), seen)
    assert _call(lite, 'render', collection='docs', objectId='a', length=12) == {
        'text': 'abcdeabcdeab',
        'offset': 0,
        'total': 1000,
        'next': 12,
        'version': _version_of([(i, i - 2, 'abcde') for i in range(2, 202)]),
    }
    assert len(_render_rows(seen)) == 3
    seen.clear()
    assert _call(lite, 'render', collection='docs', objectId='a', offset=500, length=7) == {
        'text': 'abcdeab',
        'offset': 500,
        'total': 1000,
        'next': 507,
        'version': _version_of([(i, i - 2, 'abcde') for i in range(2, 202)]),
    }
    assert [row[0] for row in _render_rows(seen)] == [100, 101]


def test_render_past_the_end_reads_one_row_and_no_content(lite):
    # The whole's length comes with the last chunk; its content is not sent when no page covers it
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', i, [1, 0], content='abcde') for i in range(50)])
    seen = []
    lite._store._conn = _CountingConnection(lite._store.connection(), seen)
    assert _call(lite, 'render', collection='docs', objectId='a', offset=250, length=5) == {
        'text': '',
        'offset': 250,
        'total': 250,
        'next': None,
        'version': _version_of([(i, i - 2, 'abcde') for i in range(2, 52)]),
    }
    assert [(row[0], row[4]) for row in _render_rows(seen)] == [(49, None)]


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


def _check_stale_version_over_the_byte_cap_is_refused_as_changed(backend, collection, stored, monkeypatch, *, capped):
    # Failing first: a chunk grown past the byte cap after page one made page two an overflow, so the reader got the
    # cap, not document_changed, and never took its restart. On an overflow, a request with a version reads the
    # version alone (render_version) and is refused as changed when it differs
    _version_seed(backend, collection)
    version = _page(backend, collection, 0)['version']
    stored(f"UPDATE {collection} SET content = '" + 'x' * 2000 + "' WHERE objectId = 'a' AND chunkId = 1")
    monkeypatch.setattr(vector, 'MAX_RESULT_BYTES', 500)
    read_alone: list = []
    # On the store's class: an operation may run on a store object other than the one the backend shows
    store_class = type(backend._store)
    real = store_class.render_version

    def counted(self, cur, coll, object_id):
        read_alone.append(object_id)
        return real(self, cur, coll, object_id)

    monkeypatch.setattr(store_class, 'render_version', counted)
    _refused_as_changed(backend, collection, 3, version)
    if not capped:
        # No reply cap reads the page here: the ordinary version check refused it, and nothing was read alone
        assert read_alone == []
        return
    assert read_alone == ['a']
    # The mutation pair: the current version, or none, still meets the cap, which stands for what is there now
    current = _call(backend, 'render', collection=collection, objectId='a', offset=0, length=3)['version']
    assert current != version
    for asked in ({'version': current}, {}):
        read_alone.clear()
        with pytest.raises(DoorQueryFailure) as failure:
            _page(backend, collection, 3, **asked)
        assert failure.value.kind == KIND_OVERFLOW
        # Read alone only for a version that could be stale; none asked reads nothing more
        assert read_alone == (['a'] if asked else [])
    # The version read meeting the operation's deadline is that timeout, never the overflow: the transaction ends on
    # it as on any statement past its bound. Failing first: every failure of the read answered the overflow. Another
    # refusal of the door's own still leaves the overflow as the answer
    import psycopg2.extensions

    for raised, kind in (
        (DoorQueryFailure(KIND_TIMEOUT, 'the deadline passed'), KIND_TIMEOUT),
        (psycopg2.extensions.QueryCanceledError('canceling statement due to statement timeout'), KIND_TIMEOUT),
        (DoorQueryFailure(KIND_QUERY, 'refused'), KIND_OVERFLOW),
    ):

        def failing(self, cur, coll, object_id, raised=raised):
            raise raised

        monkeypatch.setattr(store_class, 'render_version', failing)
        with pytest.raises(DoorQueryFailure) as failure:
            _page(backend, collection, 3, version=version)
        assert failure.value.kind == kind


def test_a_stale_version_is_refused_as_changed_where_a_chunk_grew_past_the_byte_cap_on_sqlite(
    lite, db_path, monkeypatch
):
    # SQLite reads a render page with no reply byte cap (its bound is the connection's length limit, fixed when it
    # opens), so the stale page is refused by the ordinary version check; the cap's case is the PostgreSQL test's
    _check_stale_version_over_the_byte_cap_is_refused_as_changed(
        lite, 'docs', _sqlite_stored(db_path), monkeypatch, capped=False
    )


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


def test_render_version_is_the_same_digest_on_sqlite_as_postgres_makes():
    # rr_digest makes Postgres's md5(string_agg(md5(id::text || ':' || chunkId::text || ':' || md5(content)), ','
    # ORDER BY id)) of the same rows, fed in any order: a NULL content is '', a NUL and astral characters are hashed
    # as their UTF-8
    rows = [(9, 3, 'ghi'), (2, 0, None), (2**62, 1, 'a\x00b'), (5, 2, '\U0001f600é')]
    digest = vector._RowsDigest()
    for i, k, content in rows:
        digest.step(i, k, content)
    assert f'{len(rows)}.{digest.finalize()}' == _version_of(rows)
    assert vector._RowsDigest().finalize() is None
    # Swapping two rows' content changes it; their order of arrival does not
    swapped = vector._RowsDigest()
    for i, k, content in [(9, 3, None), (2, 0, 'ghi'), (2**62, 1, 'a\x00b'), (5, 2, '\U0001f600é')]:
        swapped.step(i, k, content)
    assert swapped.finalize() != digest.finalize()
    # So does swapping two rows' chunkIds: the same rows and contents, in another order of the text
    moved = vector._RowsDigest()
    for i, k, content in [(9, 0, 'ghi'), (2, 3, None), (2**62, 1, 'a\x00b'), (5, 2, '\U0001f600é')]:
        moved.step(i, k, content)
    assert moved.finalize() != digest.finalize()


@pytest.mark.skipif(not hasattr(sqlite3.Connection, 'setlimit'), reason='Connection.setlimit is Python 3.11+')
def test_the_sqlite_connection_holds_no_value_larger_than_a_reply(lite):
    # The connection's SQLITE_LIMIT_LENGTH is the reply's bound, so no one value SQLite builds is larger
    conn = lite._store.connection()
    assert conn.getlimit(sqlite3.SQLITE_LIMIT_LENGTH) == vector.SQLITE_MAX_LENGTH == vector.MAX_RESULT_BYTES
    with pytest.raises(sqlite3.Error, match='too big'):
        conn.execute('SELECT length(zeroblob(?))', (vector.SQLITE_MAX_LENGTH + 1,)).fetchone()
    # The mutation pair: a value at the limit is built (length() reads it without copying it out)
    assert conn.execute('SELECT length(zeroblob(?))', (vector.SQLITE_MAX_LENGTH,)).fetchone() == (
        vector.SQLITE_MAX_LENGTH,
    )


class _SizedCursor(_CountingCursor):
    """A counting cursor that also records the size each fetchmany asks for."""

    def __init__(self, cursor, seen, sizes):
        super().__init__(cursor, seen)
        self._sizes = sizes

    def fetchmany(self, size=1):
        self._sizes.append(size)
        return super().fetchmany(size)


class _SizedConnection(_CountingConnection):
    def __init__(self, conn, seen, sizes):
        super().__init__(conn, seen)
        self._sizes = sizes

    def cursor(self):
        return _SizedCursor(self._conn.cursor(), self._seen, self._sizes)


def test_a_sqlite_search_reads_embeddings_in_batches_bounded_in_bytes(lite, db_path, monkeypatch):
    # Failing first: the search read 4096 embedding rows a batch, whatever their size. Only a blob of the collection's
    # width is read (any other comes back NULL), and a batch holds at most SQLITE_MAX_LENGTH (MAX_RESULT_BYTES) of them
    _call(lite, 'ensure', collection='docs', dims=2)
    _call(lite, 'upsert', collection='docs', chunks=[_chunk(f'o{i}', 0, [1, 0]) for i in range(20)])
    with _raw(db_path) as raw:
        raw.execute("UPDATE docs SET embedding = zeroblob(5000) WHERE objectId = 'o3'")
    monkeypatch.setattr(vector, 'SQLITE_MAX_LENGTH', 100)
    seen, sizes = [], []
    lite._store._conn = _SizedConnection(lite._store.connection(), seen, sizes)
    rows = _call(lite, 'search', collection='docs', embedding=encode_embedding([1, 0]), limit=50)['rows']
    assert len(rows) == 19 and 'o3' not in {row['objectId'] for row in rows}
    # 8 bytes a blob (+16 for the id and the row): 100 // 24 = 4 rows a batch
    assert sizes and set(sizes) == {4}
    assert not any(isinstance(row[1], (bytes, memoryview)) and len(row[1]) == 5000 for row in seen if len(row) == 2)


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
    conn = lite._store.connection()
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
    conn = lite._store.connection()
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
        monkeypatch.setattr(vector, 'MAX_VECTOR_TIMEOUT', -1.0)
        with pytest.raises(DoorQueryFailure) as failure:
            _call(backend, 'info', collection='docs', count=True)
        assert failure.value.kind == KIND_TIMEOUT
        assert 'MAX_VECTOR_TIMEOUT' in str(failure.value)
        # the rollback is never interrupted, and the connection stays usable
        monkeypatch.setattr(vector, 'MAX_VECTOR_TIMEOUT', 600.0)
        assert _call(backend, 'info', collection='docs')['exists'] is True
        assert not backend._store.connection().in_transaction
    finally:
        backend.close()


def test_a_sqlite_cancel_from_another_thread_interrupts_the_running_statement(db_path, monkeypatch):
    # Failing first: nothing stopped a SQLite statement before its deadline. cancel() interrupts it
    # (SQLite's own interrupt, and the progress handler for one not yet running): the operation answers timeout,
    # and the next operation opens a new connection
    endless = 'WITH RECURSIVE r(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM r) SELECT COUNT(*) FROM r'
    backend = VectorBackend(_sqlite_target(db_path))
    try:
        _call(backend, 'ensure', collection='docs', dims=2)
        monkeypatch.setitem(vector.SQLITE_SQL, 'count_documents', endless)
        running = threading.Event()
        first = backend._store.connection()
        first.set_trace_callback(lambda sql: running.set() if 'WITH RECURSIVE' in sql else None)
        thread, box = _in_thread(lambda: _call(backend, 'info', collection='docs', count=True))
        assert running.wait(5)
        backend.cancel()
        backend.cancel()
        thread.join(5)
        assert not thread.is_alive()
        assert isinstance(box.get('error'), DoorQueryFailure) and box['error'].kind == KIND_TIMEOUT
        assert _call(backend, 'info', collection='docs')['exists'] is True
        assert backend._store.connection() is not first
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


def _slots(target_key):
    from ai.egress.doors import database

    return database._open_transactions.get(target_key, 0)


def _other_view(db_path):
    """What another connection sees committed."""
    with _raw(db_path) as raw:
        return [row[0] for row in raw.execute("SELECT objectId FROM docs WHERE objectId <> 'schema' ORDER BY objectId")]


def test_an_upsert_sliced_in_a_transaction_is_all_or_nothing_on_rollback(lite, db_path):
    _call(lite, 'ensure', collection='docs', dims=2)
    key = str(db_path)
    assert _call(lite, 'begin') == {'inTransaction': True}
    assert lite.in_transaction is True and _slots(key) == 1
    assert _call(lite, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0])]) == {'written': 1}
    # the operation ran inside the handle's transaction: nothing is committed yet
    assert _other_view(db_path) == []
    # the second slice fails (another vector size): the door's own refusal undoes that slice alone
    with pytest.raises(DoorRefusal, match='vector size'):
        _call(lite, 'upsert', collection='docs', chunks=[_chunk('b', 0, [1, 0, 0])])
    assert lite.in_transaction is True
    assert _ids(_call(lite, 'get', collection='docs')['rows']) == [('a', 0)]
    assert _call(lite, 'rollback') == {'inTransaction': False}
    assert lite.in_transaction is False and _slots(key) == 0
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
    assert _slots(str(db_path)) == 0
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


def test_the_transaction_slots_are_the_database_doors(lite, db_path):
    # C13: a target's vector and database transactions are one count, MAX_OPEN_TRANSACTIONS
    from ai.egress.doors import database

    key = str(db_path)
    taken = 0
    try:
        while database._take_slot(key):
            taken += 1
        assert taken == database.MAX_OPEN_TRANSACTIONS
        # Past the bound a begin is busy (retryable, nothing begun), as the database door answers it
        with pytest.raises(DoorQueryFailure) as refusal:
            _call(lite, 'begin')
        assert refusal.value.kind == KIND_BUSY
        assert str(refusal.value) == database._TRANSACTIONS_BUSY.format(limit=database.MAX_OPEN_TRANSACTIONS)
        assert lite.in_transaction is False
        database._give_slot(key)
        taken -= 1
        _call(lite, 'begin')
        assert _slots(key) == database.MAX_OPEN_TRANSACTIONS
        _call(lite, 'commit')
        assert _slots(key) == database.MAX_OPEN_TRANSACTIONS - 1
    finally:
        for _ in range(taken):
            database._give_slot(key)
    assert _slots(key) == 0


def test_close_rolls_back_the_transaction_and_gives_its_slot_back(db_path):
    backend = VectorBackend(_sqlite_target(db_path))
    _call(backend, 'ensure', collection='docs', dims=2)
    _call(backend, 'begin')
    _call(backend, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0])])
    backend.close()
    assert _slots(str(db_path)) == 0
    assert _other_view(db_path) == []


class _RecordingPool:
    """A byte pool that records what a charge gives back to it."""

    def __init__(self):
        self.released = []

    def release_parked(self, party, size, *, person, owner):
        self.released.append(size)


def test_a_close_that_lands_after_the_operations_last_closed_check_still_closes(db_path, monkeypatch):
    # A close from another thread while the operation holds the lock, after its last look at the closed flag:
    # the close cannot take the lock, so the operation closes the connection once it lets the lock go.
    # Before: neither side closed it, and its transaction slot and retained buffer's charge were never given back
    from ai.egress.doors.charge import Charge

    backend = VectorBackend(_sqlite_target(db_path))
    _call(backend, 'ensure', collection='docs', dims=2)
    _call(backend, 'begin')
    store = backend._store
    conn = store._conn
    pool = _RecordingPool()
    store._retained = Charge(pool, 'org', 'person', 'owner', 4096)
    assert conn is not None and _slots(str(db_path)) == 1
    told = vector._waited_failure

    def close_meanwhile(failure, limit):
        # Runs inside the operation's lock, after its last closed check
        closer = threading.Thread(target=backend.close)
        closer.start()
        closer.join()
        return told(failure, limit)

    monkeypatch.setattr(vector, '_waited_failure', close_meanwhile)
    with pytest.raises(DoorRefusal, match='vector size'):
        _call(backend, 'upsert', collection='docs', chunks=[_chunk('b', 0, [1, 0, 0])])
    assert store._conn is None and not backend.in_transaction
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute('SELECT 1')
    assert _slots(str(db_path)) == 0
    assert pool.released == [4096] and store._retained is None
    assert _other_view(db_path) == []


def test_a_timeout_inside_the_transaction_aborts_it_as_postgres_would(steps_of_one, db_path, monkeypatch):
    # A statement over its bound inside the transaction is 'aborted', and the handle stays aborted until a
    # rollback or a commit (aborted_commit), so a later operation can never commit alone
    backend = VectorBackend(_sqlite_target(db_path))
    try:
        _call(backend, 'ensure', collection='docs', dims=2)
        _call(backend, 'begin')
        _call(backend, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0])])
        monkeypatch.setattr(vector, 'MAX_VECTOR_TIMEOUT', -1.0)
        with pytest.raises(DoorQueryFailure) as failure:
            _call(backend, 'get', collection='docs')
        assert failure.value.kind == KIND_ABORTED
        assert 'MAX_VECTOR_TIMEOUT' in str(failure.value) and 'begin again' in str(failure.value)
        monkeypatch.setattr(vector, 'MAX_VECTOR_TIMEOUT', 600.0)
        assert backend.in_transaction is True
        for op, args in (('get', {}), ('upsert', {'chunks': [_chunk('b', 0, [1, 0])]})):
            with pytest.raises(DoorQueryFailure) as failure:
                backend.call(op, dict(args, collection='docs'), None)
            assert failure.value.kind == KIND_ABORTED
        with pytest.raises(DoorQueryFailure) as failure:
            _call(backend, 'commit')
        assert failure.value.kind == KIND_ABORTED_COMMIT
        assert backend.in_transaction is False and _slots(str(db_path)) == 0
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
        monkeypatch.setattr(vector, 'MAX_VECTOR_TIMEOUT', -1.0)
        with pytest.raises(DoorQueryFailure):
            _call(backend, 'get', collection='docs')
        monkeypatch.setattr(vector, 'MAX_VECTOR_TIMEOUT', 600.0)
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
    assert _other_view(db_path) == [] and _slots(str(db_path)) == 0


# ==== Postgres: the statements are rocketride_vector's ========================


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


# ==== Postgres: a recording connection ========================================

#: The byte guard's random suffix, fixed for the tests (autouse fixture below)
SUFFIX = 'feed'


@pytest.fixture(autouse=True)
def _fixed_guard_suffix(monkeypatch):
    monkeypatch.setattr(vector, '_guard_suffix', lambda: SUFFIX)


#: The statement inside a byte guard, and the cap the guard holds its rows to
_GUARD_INNER = re.compile(r' AS rr_row_feed FROM \((.*)\) AS rr_src_feed[ ]', re.S)
_GUARD_CAP = re.compile(r'(\d+)\) AS rr_over_feed ')


def _inner(sql):
    """The statement inside the byte guard, or ``sql`` itself when it is not guarded."""
    found = _GUARD_INNER.search(sql)
    return found.group(1) if found else sql


def _as_text(value):
    """A value as PostgreSQL's text output writes it (a boolean ``true``/``false``)."""
    return ('true' if value else 'false') if isinstance(value, bool) else str(value)


def _serve(sql, result, served):
    """
    What PostgreSQL sends of ``result`` under the byte guard's SQL: the columns it names, in its order (a dict
    answer by name, a tuple one by position), each row's values sized as text; every row is sent, with the running
    total from the one that passes the cap on as NULLs flagged over, per row each row over the cap alone so.
    ``served`` collects every row sent.
    """
    select_list = sql[: sql.index(' AS rr_over_feed ')]
    names = [name.lower() for name in re.findall(r' END AS (\w+)', select_list)]
    cap = int(_GUARD_CAP.search(sql).group(1))
    running = 'rr_total_feed' in sql
    sent, total = [], 0
    for record in result:
        row = tuple(record.get(name) for name in names) if isinstance(record, dict) else tuple(record)
        size = sum(len(_as_text(value).encode('utf-8')) for value in row if value is not None)
        total = total + size if running else size
        sent.append((None,) * len(row) + (True,) if total > cap else row + (False,))
    served.extend(sent)
    return names, sent


def _guarded(inner, columns, cap=None, keep=None):
    """The byte guard around ``inner`` (running total), written out here so the tests hold the exact text sent."""
    cap = vector.MAX_RESULT_BYTES if cap is None else cap
    # Each value sized as the text of a one-column row of it: record_out, never a cast a user can define
    size = ' OPERATOR(pg_catalog.+) '.join(
        f'COALESCE(pg_catalog.octet_length((ROW(rr_src_feed.{c}))::pg_catalog.text)::pg_catalog.int8, 0)'
        for c in columns
    )
    picked = ', '.join(f'rr_src_feed.{c}' for c in columns)
    values = ', '.join(
        f'CASE WHEN (rr_total_feed OPERATOR(pg_catalog.<=) {cap}) THEN rr_run_feed.{c} END AS {c}' for c in columns
    )
    where = f' WHERE {keep}' if keep else ''
    return (
        f'SELECT {values}, (rr_total_feed OPERATOR(pg_catalog.>) {cap}) AS rr_over_feed '
        'FROM (SELECT rr_sized_feed.*, pg_catalog.sum(rr_row_feed) OVER (ROWS BETWEEN UNBOUNDED PRECEDING AND '
        'CURRENT ROW) AS rr_total_feed '
        f'FROM (SELECT {picked}, ({size}) AS rr_row_feed FROM ({inner}) AS rr_src_feed{where} OFFSET 0) '
        'AS rr_sized_feed) AS rr_run_feed'
    )


#: The columns a read of stored rows sends: every one but the embedding, unless the call asks for it
ROW_COLUMNS = (
    'id',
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
)


#: The bound a statement is sent after in its own string (vector.BOUND_PREFIX), and its milliseconds
_BOUND_PREFIX = re.compile(r'SET LOCAL statement_timeout = (\d+); ')


class _Cursor:
    """
    A psycopg2 cursor. A plain one receives its whole result at ``execute`` (libpq buffers it); a named
    (server-side) one only what each ``fetchmany`` asks for. ``conn.received`` counts the rows that reached
    the client.
    """

    def __init__(self, conn, name=None):
        self.conn = conn
        self.name = name
        self.rows = []
        self.rowcount = -1
        self.description = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        # One round trip as sent; a statement sent after its bound in the same string is recorded as the bound
        # (as the separate SET would be) and then the statement, so what was sent reads the same either way
        self.conn.round_trips.append(sql)
        prefixed = _BOUND_PREFIX.match(sql)
        if prefixed:
            bound = (PG_SQL['set_statement_timeout'], (int(prefixed.group(1)),))
            self.conn.executed.append(bound)
            self.conn.trail.append(bound)
            sql = sql[prefixed.end() :]
        self.conn.executed.append((sql, params))
        self.conn.trail.append((sql, params))
        result = self.conn.respond(sql, params)
        if isinstance(result, BaseException):
            raise result
        self.description = None
        if self.name is not None and ' AS rr_over_feed ' in sql and not isinstance(result, int):
            # The byte guard, as the server runs it: only the columns it names, the flag last
            names, self.rows = _serve(sql, result, self.conn.served)
            self.description = [(name,) for name in names] + [('rr_over_feed',)]
            self.rowcount = len(self.rows)
        elif isinstance(result, int):
            self.rows, self.rowcount = [], result
        elif result and isinstance(result[0], dict):
            names = list(result[0])
            self.description = [(name,) for name in names]
            self.rows, self.rowcount = [tuple(record[name] for name in names) for record in result], len(result)
        else:
            self.rows, self.rowcount = list(result), len(result)
        if self.name is None:
            self.conn.received += len(self.rows)

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return list(self.rows)

    def fetchmany(self, size):
        batch, self.rows = self.rows[:size], self.rows[size:]
        if self.name is not None:
            self.conn.received += len(batch)
            self.conn.fetches.append(size)
            self.conn.trail.append(('FETCH', size))
        return batch

    def close(self):
        if self.name is not None:
            self.conn.named_closed.append(self.name)
            # How many rollbacks had run when it closed: a refused read closes it before its rollback
            self.conn.rollbacks_at_close.append(self.conn.rollbacks)


class _Conn:
    """A psycopg2 connection that records what it is sent and answers from a table of markers."""

    def __init__(self, answers):
        self.executed = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = 0
        self.autocommit = True
        self.answers = answers
        self.named = []
        self.named_closed = []
        self.received = 0
        self.fetches = []
        # Every row the byte guard sent, as it went on the wire (the flag last)
        self.served = []
        self.rollbacks_at_close = []
        # Every statement with its values, every FETCH of a named cursor and every COMMIT, in order
        self.trail = []
        # Every string sent on a cursor, as sent: one round trip each
        self.round_trips = []
        # psycopg2's connection.cancel(), called from the canceller's thread (Backend.cancel)
        self.cancels = 0
        self.on_cancel = None

    def cancel(self):
        self.cancels += 1
        if self.on_cancel is not None:
            self.on_cancel()

    def bounds(self):
        """The time left each bound sent, in milliseconds, in order."""
        return [params[0] for sql, params in self.trail if sql == PG_SQL['set_statement_timeout']]

    def respond(self, sql, params):
        if sql == PG_SQL['ann_index_exists']:
            answer = self.answers.get('ann_index', [(True,)])
        else:
            # the longest marker the statement holds: COUNT(DISTINCT before COUNT(
            markers = [marker for marker in self.answers if marker != 'ann_index' and marker in sql]
            answer = self.answers[max(markers, key=len)] if markers else []
        return answer(sql, params) if callable(answer) else answer

    def cursor(self, name=None):
        if name is not None:
            self.named.append(name)
        return _Cursor(self, name)

    def commit(self):
        self.commits += 1
        self.trail.append(('COMMIT', None))

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = 1

    def statements(self):
        """What was sent, less each transaction's statement timeout; a read as the statement inside its byte guard."""
        return [(_inner(sql), params) for sql, params in self.executed if sql != PG_SQL['set_statement_timeout']]

    def searches(self):
        return [(_inner(sql), params) for sql, params in self.executed if ' AS distance ' in sql]


#: The marker of a read's setup-record statement: longer than the write's control_row marker
SETUP = 'SELECT vectorSize, modelName, COUNT(*) OVER ()'

DEFAULT_ANSWERS = {
    'pg_tables': [(True,)],
    'SELECT vectorSize, modelName': [(3, 'm1')],
    SETUP: [(3, 'm1', 1)],
    'pg_extension': [('0.8.0',)],
    'pg_opclass': [('vector_cosine_ops',)],
    'COUNT(': [(0,)],
    # A collection's columns, as pg_attribute names them (unquoted: folded to lower case)
    'pg_attribute': [(name.lower(),) for name in vector.COLLECTION_COLUMNS],
}


@pytest.fixture
def pg(monkeypatch):
    backend = VectorBackend(
        Target(key='user:o:u', kind='user', owner_id='u', org_id='o', dialect='postgresql', url=PG_URL)
    )
    backend.answers = dict(DEFAULT_ANSWERS)
    backend.conns = []

    def connect():
        conn = _Conn(backend.answers)
        backend.conns.append(conn)
        return conn

    monkeypatch.setattr(backend._store, '_connect', connect)
    yield backend
    backend.close()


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


def _fill(key, collection='docs', **parts):
    return PG_SQL[key].format(collection=pg_relation(collection), **parts)


def _record(i, distance=None, **fields):
    record = {
        'id': i,
        'content': f'c{i}',
        'objectid': f'o{i}',
        'nodeid': None,
        'parent': None,
        'permissionid': None,
        'isdeleted': False,
        'chunkid': 0,
        'istable': None,
        'tableid': None,
        'vectorsize': 2,
        'modelname': '',
        'embedding': '[1,0]',
    }
    record.update(fields)
    if distance is not None or 'distance' in fields:
        record['distance'] = distance
    return record


def test_pg_each_op_is_a_transaction_with_a_statement_timeout(pg, monkeypatch):
    # Each statement and the COMMIT is bounded by the operation's time left: with no time passing, all of it
    now = [1000.0]
    monkeypatch.setattr(graph, '_now', lambda: now[0])
    _call(pg, 'info', collection='docs')
    _call(pg, 'info', collection='docs')
    (conn,) = pg.conns
    assert conn.bounds() and set(conn.bounds()) == {600000}
    assert conn.commits == 2 and conn.rollbacks == 0
    assert pg.dialect == 'postgresql' and pg.in_transaction is False


def _pg_jump(now, seconds, answer):
    """An answer that moves the fake clock on by ``seconds`` when its statement runs."""

    def run(sql, params):
        now[0] += seconds
        return answer

    return run


def test_pg_every_statement_fetch_and_commit_is_bounded_by_the_time_left(pg, monkeypatch):
    # Failing first: one SET LOCAL statement_timeout of 300 s opened each operation, and every statement
    # after it, each FETCH of a read among them, had the whole 300 s again, so an operation could run 300 s a
    # statement. Now each statement, each FETCH and the COMMIT is sent after the bound of the time left: 100 s of
    # MAX_VECTOR_TIMEOUT's 600 pass at the existence check, and the read, its FETCHes and the COMMIT get the 500 left
    now = [1000.0]
    monkeypatch.setattr(graph, '_now', lambda: now[0])
    pg.answers['pg_tables'] = _pg_jump(now, 100.0, [(True,)])
    pg.answers['ORDER BY objectId'] = [_record(i, objectid=f'o{i}') for i in range(3)]
    assert len(_call(pg, 'get', collection='docs')['rows']) == 3
    (conn,) = pg.conns
    trail = conn.trail
    bound = PG_SQL['set_statement_timeout']
    for index, (sql, _) in enumerate(trail):
        if sql != bound:
            assert trail[index - 1][0] == bound, sql
    assert conn.bounds()[0] == 600000 and set(conn.bounds()[1:]) == {500000}
    assert sum(sql == 'FETCH' for sql, _ in trail) == 2
    assert trail[-2:] == [(bound, (500000,)), ('COMMIT', None)]


def test_pg_a_statement_carries_its_bound_in_the_same_round_trip(pg):
    # An upsert of n chunks is n INSERTs, and the bound must not double them. Each plain
    # statement is sent as one string, its bound first; the bound goes alone only before the COMMIT (connection
    # .commit) and a server-side cursor's DECLARE and FETCH, which psycopg2 writes itself
    _call(pg, 'upsert', collection='docs', chunks=[_chunk(f'o{i}', 1, [1, 0, 0]) for i in range(5)])
    (conn,) = pg.conns
    inserts = [sql for sql in conn.round_trips if 'INSERT INTO' in sql]
    assert len(inserts) == 5
    assert all(re.match(r'SET LOCAL statement_timeout = \d+; INSERT INTO public\."docs" ', sql) for sql in inserts)
    alone = [sql for sql in conn.round_trips if sql == PG_SQL['set_statement_timeout']]
    assert len(alone) == 1 and conn.commits == 1
    # Every round trip but the COMMIT's bound carries a statement of its own
    assert len(conn.round_trips) == len([sql for sql in conn.round_trips if _BOUND_PREFIX.match(sql)]) + 1


def test_pg_the_operations_limit_is_600_seconds_and_its_words_name_it():
    # The vector door's ceiling is 600 s, beside the graph door's MAX_GRAPH_TIMEOUT, and an operation
    # past it answers in words that name the limit
    assert vector.MAX_VECTOR_TIMEOUT == 600.0 == graph.MAX_GRAPH_TIMEOUT
    assert vector._timeout_message() == (
        'the vector operation ran over its limit of 600 s (MAX_VECTOR_TIMEOUT) and was stopped'
    )


def test_pg_nothing_is_sent_once_the_operations_time_is_over(pg, monkeypatch):
    # The deadline passes at the existence check: the read is never sent, the transaction is rolled back, and the
    # operation answers timeout in the door's words
    now = [1000.0]
    monkeypatch.setattr(graph, '_now', lambda: now[0])
    pg.answers['pg_tables'] = _pg_jump(now, 601.0, [(True,)])
    with pytest.raises(DoorQueryFailure) as failure:
        _call(pg, 'get', collection='docs')
    assert failure.value.kind == KIND_TIMEOUT and 'MAX_VECTOR_TIMEOUT' in str(failure.value)
    (conn,) = pg.conns
    assert not any(' AS rr_over_feed ' in sql for sql, _ in conn.executed)
    assert conn.rollbacks == 1 and conn.commits == 0


def test_pg_the_time_running_out_in_a_transaction_aborts_it_as_a_statement_over_its_bound_does(pg, monkeypatch):
    # The same rule holds for the deadline between two statements: the transaction is aborted, never half-continued
    now = [1000.0]
    monkeypatch.setattr(graph, '_now', lambda: now[0])
    _call(pg, 'begin')
    pg.answers['pg_tables'] = _pg_jump(now, 601.0, [(True,)])
    with pytest.raises(DoorQueryFailure) as failure:
        _call(pg, 'get', collection='docs')
    assert failure.value.kind == KIND_ABORTED and 'begin again' in str(failure.value)
    assert pg.in_transaction is True
    with pytest.raises(DoorQueryFailure) as failure:
        _call(pg, 'commit')
    assert failure.value.kind == KIND_ABORTED_COMMIT
    assert _slots(PG_KEY) == 0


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


def _pg_blocked(pg, entered, released, error):
    """An answer that blocks its statement until ``released``, then raises ``error``; a cancel releases it."""

    def run(sql, params):
        pg.conns[-1].on_cancel = released.set
        entered.set()
        released.wait(10)
        return error

    return run


def test_pg_cancel_from_another_thread_ends_a_blocked_read_promptly(pg, monkeypatch):
    # Failing first: a statement blocked on the server held its worker and the handle's lock for as long
    # as it ran. cancel() runs psycopg2's cancel from a thread of its own: the statement fails, the operation answers
    # timeout at once, no socket is shut, and the connection is closed; a second cancel does nothing more
    shut = []
    monkeypatch.setattr(vector, 'shut_socket', shut.append)
    entered, released = threading.Event(), threading.Event()
    pg.answers['ORDER BY objectId'] = _pg_blocked(
        pg, entered, released, psycopg2.errors.QueryCanceled('canceling statement due to user request')
    )
    thread, box = _in_thread(lambda: _call(pg, 'get', collection='docs'))
    assert entered.wait(5)
    pg.cancel()
    pg.cancel()
    thread.join(5)
    assert not thread.is_alive()
    assert isinstance(box.get('error'), DoorQueryFailure) and box['error'].kind == KIND_TIMEOUT
    (conn,) = pg.conns
    assert conn.cancels == 1 and shut == [] and conn.closed == 1
    # The next operation opens a new connection
    pg.answers['ORDER BY objectId'] = []
    assert _call(pg, 'get', collection='docs') == {'rows': []}
    assert len(pg.conns) == 2


def test_pg_cancel_shuts_the_socket_when_the_drivers_cancel_does_not_end_the_call(pg, monkeypatch):
    # A cancel request a pooler loses: after CANCEL_GRACE the socket is shut under the blocked statement, which
    # returns as a lost connection, answered timeout
    monkeypatch.setattr(graph, 'CANCEL_GRACE', 0.2)
    entered, released = threading.Event(), threading.Event()
    shut = []

    def fake_shut(conn):
        shut.append(conn)
        released.set()

    monkeypatch.setattr(vector, 'shut_socket', fake_shut)

    def blocked(sql, params):
        entered.set()
        released.wait(10)
        return psycopg2.OperationalError('server closed the connection unexpectedly')

    pg.answers['ORDER BY objectId'] = blocked
    thread, box = _in_thread(lambda: _call(pg, 'get', collection='docs'))
    assert entered.wait(5)
    pg.cancel()
    thread.join(5)
    assert not thread.is_alive()
    (conn,) = pg.conns
    assert shut == [conn] and conn.cancels == 1
    assert box['error'].kind == KIND_TIMEOUT


def test_pg_cancel_in_a_transaction_ends_it_and_gives_the_slot_back(pg, monkeypatch):
    # The cancelled connection is never used again, so the handle's own transaction ends with it, and the words
    # say so; its slot is given back and a later commit finds none open
    monkeypatch.setattr(vector, 'shut_socket', lambda conn: None)
    _call(pg, 'begin')
    _call(pg, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0, 0])])
    entered, released = threading.Event(), threading.Event()
    pg.answers['ORDER BY objectId'] = _pg_blocked(
        pg, entered, released, psycopg2.errors.QueryCanceled('canceling statement due to user request')
    )
    thread, box = _in_thread(lambda: _call(pg, 'get', collection='docs'))
    assert entered.wait(5)
    pg.cancel()
    thread.join(5)
    assert box['error'].kind == KIND_TIMEOUT and vector.CANCELLED_IN_TRANSACTION in str(box['error'])
    assert pg.in_transaction is False and _slots(PG_KEY) == 0
    assert pg.conns[0].closed == 1 and pg.conns[0].commits == 0
    with pytest.raises(DoorQueryFailure) as failure:
        _call(pg, 'commit')
    assert failure.value.kind == KIND_NO_TRANSACTION


def test_pg_cancel_with_nothing_running_does_nothing_and_a_fast_call_is_untouched(pg):
    # The mutation pair: a cancel with no operation running reaches nothing, and operations that end in time keep
    # their connection
    pg.cancel()
    pg.answers['ORDER BY objectId'] = [_record(1)]
    assert len(_call(pg, 'get', collection='docs')['rows']) == 1
    pg.cancel()
    pg.cancel()
    assert len(_call(pg, 'get', collection='docs')['rows']) == 1
    (conn,) = pg.conns
    assert conn.cancels == 0 and conn.closed == 0


@pytest.mark.parametrize(
    'metric,opclass',
    [('cosine', 'vector_cosine_ops'), ('l2', 'vector_l2_ops'), ('inner_product', 'vector_ip_ops')],
)
def test_pg_ensure_creates_the_table_index_and_setup_record(pg, metric, opclass):
    pg.answers['pg_tables'] = [(False,)]
    reply = _call(
        pg, 'ensure', collection='Docs', dims=3, metric=metric, model='m1', index={'m': 40, 'efConstruction': 50}
    )
    assert reply == {'created': True, 'dims': 3, 'metric': vector.METRIC_ALIASES.get(metric, metric), 'model': 'm1'}
    (conn,) = pg.conns
    sent = conn.statements()
    assert sent[0] == (PG_SQL['lock_collection'], ('rocketride.vector:docs',))
    assert sent[1] == (PG_SQL['check_collection_exists'], ('docs',))
    assert sent[2] == (_fill('create_collection', 'Docs', vector_size=3), None)
    # ef_construction is raised to 2 * m, as rocketride_vector raised it
    assert sent[3] == (
        _fill('create_hnsw_index', 'Docs', index_name='Docs_embedding_hnsw', opclass=opclass, m=40, ef_construction=80),
        None,
    )
    insert_sql, values = sent[4]
    assert insert_sql == _fill(
        'insert_chunk', 'Docs', columns=', '.join(vector.CHUNK_COLUMNS), placeholders=', '.join(['%s'] * 12)
    )
    assert values == ['', 'schema', None, None, None, True, 0, None, None, 3, 'm1', '[0.0,0.0,0.0]']
    assert len(sent) == 5 and conn.commits == 1


def test_pg_ensure_defaults_the_index_parameters(pg):
    pg.answers['pg_tables'] = [(False,)]
    _call(pg, 'ensure', collection='docs', dims=3)
    (conn,) = pg.conns
    expected = _fill(
        'create_hnsw_index', index_name='docs_embedding_hnsw', opclass='vector_cosine_ops', m=16, ef_construction=64
    )
    assert (expected, None) in conn.statements()


@pytest.mark.parametrize('length', [48, 49, 62, 63])
def test_pg_ensure_names_a_long_collections_index_within_63_characters_and_never_the_tables_name(pg, length):
    # Failing first: '<63 chars>_embedding_hnsw' was cut by PostgreSQL to the table's own name, so CREATE INDEX
    # IF NOT EXISTS skipped it and the collection had no index and no recorded metric
    collection = 'C' + 'x' * (length - 1)
    pg.answers['pg_tables'] = [(False,)]
    _call(pg, 'ensure', collection=collection, dims=3)
    (conn,) = pg.conns
    (index_sql,) = [sql for sql, _ in conn.statements() if sql.startswith('CREATE INDEX')]
    index_name = index_sql.split()[5]
    assert len(index_name) <= 63 and index_name.lower() != collection.lower()
    if length <= 48:
        assert index_name == f'{collection}_embedding_hnsw'
    # Two long collections that share their first 38 characters still name two indexes
    assert vector.hnsw_index_name('a' * 63) != vector.hnsw_index_name('a' * 62 + 'b')


def test_pg_ensure_skips_the_index_past_hnsw_max_dims(pg):
    pg.answers['pg_tables'] = [(False,)]
    _call(pg, 'ensure', collection='docs', dims=vector.HNSW_MAX_DIMS + 1)
    (conn,) = pg.conns
    assert not any('CREATE INDEX' in sql for sql, _ in conn.executed)
    assert (_fill('create_collection', vector_size=vector.HNSW_MAX_DIMS + 1), None) in conn.statements()


def test_pg_ensure_of_an_existing_collection(pg):
    assert _call(pg, 'ensure', collection='docs', dims=3, model='m1') == {
        'created': False,
        'dims': 3,
        'metric': 'cosine',
        'model': 'm1',
    }
    with pytest.raises(DoorRefusal, match='3 dimensions, not 4'):
        _call(pg, 'ensure', collection='docs', dims=4, model='m1')
    with pytest.raises(DoorRefusal, match="embedded with 'm1', not 'm2'"):
        _call(pg, 'ensure', collection='docs', dims=3, model='m2')
    (conn,) = pg.conns
    assert conn.rollbacks == 2
    assert (_fill('control_row'), ('schema',)) in conn.statements()


def test_pg_info_counts_every_row(pg):
    pg.answers['COUNT('] = [(5,)]
    assert _call(pg, 'info', collection='docs', count=True) == {
        'exists': True,
        'dims': 3,
        'model': 'm1',
        'count': 5,
        'metric': 'cosine',
        'setupRows': 1,
    }
    (conn,) = pg.conns
    assert (_fill('count_documents'), None) in conn.statements()


def test_pg_info_without_count_is_the_nodes_pg_tables_check_and_the_setup_record(pg):
    # No COUNT(*) unless asked; rocketride_vector's existence check was one pg_tables lookup
    assert _call(pg, 'info', collection='docs') == {
        'exists': True,
        'dims': 3,
        'model': 'm1',
        'metric': 'cosine',
        'setupRows': 1,
    }
    (conn,) = pg.conns
    assert (_fill('count_documents'), None) not in conn.statements()
    assert (_fill('setup_record'), ('schema',)) in conn.statements()
    assert (_fill('control_row'), ('schema',)) not in conn.statements()


@pytest.mark.parametrize('setup, expected', [([], (0, '', 0)), ([(3, 'm1', 2)], (3, 'm1', 2))])
def test_pg_info_tolerates_none_or_several_setup_records_as_the_nodes_reads_did(pg, setup, expected):
    # rocketride_vector's reads asked pg_tables only; a read reports the first record and how many
    pg.answers[SETUP] = setup
    body = _call(pg, 'info', collection='docs')
    assert (body['dims'], body['model'], body['setupRows']) == expected


def test_pg_filter_is_rocketride_vectors_where_clause(pg):
    doc_filter = _filter(
        nodeId='n1',
        isTable=True,
        tableIds=[1, 2],
        parent='/p',
        permissions=[7],
        objectIds=['a', 'b'],
        chunkIds=[0, 3],
        minChunkId=0,
        maxChunkId=9,
    )
    _call(pg, 'get', collection='docs', filter=doc_filter, limit=5, offset=10)
    where = (
        'WHERE nodeId = %s AND isTable = %s AND tableId = ANY(%s) AND parent = %s AND permissionId = ANY(%s) '
        'AND objectId = ANY(%s) AND isDeleted = %s AND chunkId = ANY(%s) AND chunkId >= %s AND chunkId <= %s'
    )
    (conn,) = pg.conns
    assert conn.statements()[-1] == (
        _fill('get_documents', where_clause=where),
        ['n1', True, [1, 2], '/p', [7], ['a', 'b'], False, [0, 3], 0, 9, 5, 10],
    )
    # isDeleted True drops the clause (live and deleted rows); the filter's limit None is unbounded
    _call(pg, 'get', collection='docs', filter=_filter(isDeleted=True, limit=None, offset=3))
    assert conn.statements()[-1] == (_fill('get_documents', where_clause=''), [MAX_ROWS + 1, 3])
    # isDeleted False is the same as None: live rows only
    _call(pg, 'get', collection='docs', filter=_filter(isDeleted=False))
    assert conn.statements()[-1] == (_fill('get_documents', where_clause='WHERE isDeleted = %s'), [False, 25, 0])


def test_pg_get_returns_whole_rows(pg):
    pg.answers['ORDER BY objectId'] = [_record(1, objectid='a', embedding='[0.5,-1]', isdeleted=True)]
    (row,) = _call(pg, 'get', collection='docs', filter=_filter(isDeleted=True), withEmbeddings=True)['rows']
    assert row == {
        'id': 1,
        'content': 'c1',
        'objectId': 'a',
        'nodeId': None,
        'parent': None,
        'permissionId': None,
        'isDeleted': True,
        'chunkId': 0,
        'isTable': None,
        'tableId': None,
        'vectorSize': 2,
        'modelName': '',
        'embedding': encode_embedding([0.5, -1]),
    }
    # Without withEmbeddings the row has no embedding
    (row,) = _call(pg, 'get', collection='docs', filter=_filter(isDeleted=True))['rows']
    assert set(row) == ROW_FIELDS


def test_pg_reads_go_through_a_server_side_cursor_closed_before_the_commit(pg):
    pg.answers['ORDER BY objectId'] = [_record(i) for i in range(3)]
    pg.answers[' AS distance '] = [_record(1, 0.0)]
    _call(pg, 'get', collection='docs')
    _call(pg, 'keyword', collection='docs', text='c')
    _call(pg, 'search', collection='docs', embedding=encode_embedding([1, 0]))
    (conn,) = pg.conns
    assert conn.named == ['rr_vector_rows'] * 3 == conn.named_closed


def test_pg_an_unbounded_get_is_fetched_only_to_the_row_past_the_row_cap(pg, monkeypatch):
    # Failing first: records() called fetchall on a plain cursor, so libpq held the whole result before the cap
    pg.answers['ORDER BY objectId'] = [_record(i) for i in range(50)]
    monkeypatch.setattr(vector, 'MAX_ROWS', 3)
    with pytest.raises(DoorQueryFailure) as failure:
        _call(pg, 'get', collection='docs', limit=None)
    assert failure.value.kind == KIND_OVERFLOW
    (conn,) = pg.conns
    # the pg_tables answer (one row, on the plain cursor), then one row, then the three up to the one past the cap
    assert conn.received == 1 + 4
    assert conn.rollbacks == 1 and conn.commits == 0


def test_pg_a_read_is_fetched_only_to_the_row_that_passes_the_byte_cap(pg, monkeypatch):
    records = [_record(i, objectid=f'o{i:02d}', content='x' * 100) for i in range(10, 60)]
    pg.answers['ORDER BY objectId'] = records
    rows = _call(pg, 'get', collection='docs', limit=None)['rows']
    sizes = [len(json.dumps(row, default=str, separators=(',', ':')).encode('utf-8')) + 1 for row in rows]
    # every row is the same size: the fifth passes the cap
    assert len(set(sizes)) == 1
    monkeypatch.setattr(vector, 'MAX_RESULT_BYTES', 2 + sum(sizes[:5]) - 1)
    before = pg.conns[0].received
    with pytest.raises(DoorQueryFailure) as failure:
        _call(pg, 'get', collection='docs', limit=None)
    assert failure.value.kind == KIND_OVERFLOW
    # one row first, then as many as fit the room left at FETCH_ROW_THRESHOLD each (one, under so small a cap), up
    # to the one that passes: five, never the fifty
    assert pg.conns[0].received - before == 1 + 5


def test_pg_after_one_large_row_every_fetch_takes_one_row(pg, monkeypatch):
    # Failing first: the batch followed the largest row so far, so after a 500-character row the next fetch took
    # 64 MiB // ~700 rows, however large they were. Once a row read passes FETCH_ROW_THRESHOLD, one row a fetch
    monkeypatch.setattr(vector, 'FETCH_ROW_THRESHOLD', 200)
    records = [_record(0, content='x' * 500)] + [_record(i, objectid=f'o{i:02d}') for i in range(1, 40)]
    pg.answers['ORDER BY objectId'] = records
    assert len(_call(pg, 'get', collection='docs', limit=None)['rows']) == 40
    (conn,) = pg.conns
    assert conn.fetches == [1] * 41


def test_pg_a_large_row_left_out_ends_batching_too(pg, monkeypatch):
    # A search's row under MIN_SIMILARITY_SCORE is never kept, but if it is read it is sized for the batch all the
    # same. On Postgres the guard's keep condition now leaves such a row on the server (the live test shows it);
    # this stand-in sends it anyway, to hold the reader's own rule
    monkeypatch.setattr(vector, 'FETCH_ROW_THRESHOLD', 200)
    far = _record(0, 2.0, content='x' * 500)  # cosine distance 2: score -1, left out
    pg.answers[' AS distance '] = [far] + [_record(i, 0.0) for i in range(1, 10)]
    assert len(_call(pg, 'search', collection='docs', embedding=encode_embedding([1, 0]), limit=None)['rows']) == 9
    (conn,) = pg.conns
    assert conn.fetches == [1] * 11


def test_pg_rows_under_the_threshold_batch_by_the_room_left(pg, monkeypatch):
    # The mutation pair: small rows batch, never more of them than fit the room left at the threshold's size each
    monkeypatch.setattr(vector, 'FETCH_ROW_THRESHOLD', 1_000_000)
    pg.answers['ORDER BY objectId'] = [_record(i, objectid=f'o{i:03d}') for i in range(300)]
    assert len(_call(pg, 'get', collection='docs', limit=None)['rows']) == 300
    (conn,) = pg.conns
    assert conn.fetches[0] == 1 and conn.fetches[1] == vector.MAX_RESULT_BYTES // 1_000_000
    assert all(size * 1_000_000 <= vector.MAX_RESULT_BYTES for size in conn.fetches)


class _SettleGate:
    """A connection's PostgreSQL gate as the vector door uses it: nothing flagged, each settle recorded."""

    def __init__(self):
        self.settles = []
        self.defaults = []
        self.released = 0

    def flagged(self):
        return None

    def arm_default(self, reply_bytes_left=None, *, deadline=None):
        self.defaults.append(reply_bytes_left)

    def settle(self, kept_reply_bytes):
        self.settles.append(kept_reply_bytes)

    def release(self):
        self.released += 1

    def cancel(self):
        pass

    def close(self):
        pass


def test_pg_a_read_settles_its_gate_to_the_reply_bytes_the_operation_keeps(pg, monkeypatch):
    # As each batch of a read's rows is consumed, the gate's reservation is set down to the reply bytes
    # the operation keeps so far (cumulative from its start); without it a read held its whole wire reservation
    gate = _SettleGate()
    connect = pg._store._connect

    def gated():
        conn = connect()
        pg._store._gate = gate
        return conn

    monkeypatch.setattr(pg._store, '_connect', gated)
    monkeypatch.setattr(vector, 'FETCH_ROW_THRESHOLD', 1_000_000)
    pg.answers['ORDER BY objectId'] = [_record(i, objectid=f'o{i:03d}') for i in range(300)]
    rows = _call(pg, 'get', collection='docs', limit=None)['rows']
    kept = sum(len(json.dumps(row, default=str, separators=(',', ':')).encode('utf-8')) + 1 for row in rows)
    assert len(gate.settles) >= len(pg.conns[0].fetches)
    assert gate.settles == sorted(gate.settles) and gate.settles[-1] == kept > 0
    # Its reservation goes back when the operation ends (the pair: without gate.release() this fails)
    assert gate.released == 1
    # The mutation pair: the next operation starts from nothing kept, never from the last one's bytes
    gate.settles.clear()
    pg.answers['ORDER BY objectId'] = []
    _call(pg, 'get', collection='docs')
    assert gate.settles and gate.settles[0] == 0
    assert gate.released == 2
    # A failed operation gives its reservation back too
    pg.answers['ORDER BY objectId'] = psycopg2.errors.QueryCanceled('canceling statement due to user request')
    with pytest.raises(Exception):
        _call(pg, 'get', collection='docs')
    assert gate.released == 3


def test_pg_render_reads_the_page_through_the_server_side_cursor_and_stops_at_it(pg):
    # render_page sends the chunks the page covers; the reader stops at the one that fills the page and never
    # reads the row after it
    version = {'n_rows': 4, 'digest': 'c' * 32}
    pg.answers['AS pos_end'] = [
        {'chunk_id': 1, 'len': 3, 'pos_end': 6, 'total': 9, 'content': 'def', **version},
        {'chunk_id': 2, 'len': 3, 'pos_end': 9, 'total': 9, 'content': 'ghi', **version},
        {'chunk_id': 3, 'len': 0, 'pos_end': 9, 'total': 9, 'content': 'never read', **version},
    ]
    assert _call(pg, 'render', collection='docs', objectId='a', offset=3, length=4) == {
        'text': 'defg',
        'offset': 3,
        'total': 9,
        'next': 7,
        'version': '4.' + 'c' * 32,
    }
    (conn,) = pg.conns
    assert (
        _fill('render_page'),
        (3, 7, 'a', 0, vector.RENDER_WINDOW, 'a', 0, vector.RENDER_WINDOW, 'a', 0, vector.RENDER_WINDOW, 3, 7),
    ) in conn.statements()
    assert conn.named == ['rr_vector_rows'] == conn.named_closed
    # the third row came in the second batch but was never used
    assert conn.commits == 1


# ==== Postgres: every read bounded in bytes on the server ======================

#: What a cosine search keeps, as the server reads it: a finite distance scoring at least MIN_SIMILARITY_SCORE
COSINE_KEEP = (
    "(distance OPERATOR(pg_catalog.<) 'Infinity'::pg_catalog.float8) AND "
    "((1::pg_catalog.float8 OPERATOR(pg_catalog.-) distance) OPERATOR(pg_catalog.>=) '0.2'::pg_catalog.float8)"
)


def test_pg_every_read_sends_its_statement_inside_the_byte_guard(pg):
    # Failing first: the reads went to the server-side cursor as written, so a FETCH could bring back its batch of
    # rows of any size. Each is now wrapped: the columns the reply uses (the embedding only when asked), at most
    # MAX_RESULT_BYTES of their values, the crossing row as NULLs and the flag, nothing after it
    pg.answers['GROUP BY'] = []
    pg.answers['COUNT(DISTINCT'] = [(0,)]
    _call(pg, 'get', collection='docs')
    _call(pg, 'get', collection='docs', withEmbeddings=True)
    _call(pg, 'keyword', collection='docs', text='fox', limit=7)
    _call(pg, 'search', collection='docs', embedding=encode_embedding([1, 0]), limit=3)
    _call(pg, 'list', collection='docs')
    _call(pg, 'paths', collection='docs')
    (conn,) = pg.conns
    named = [(sql, params) for sql, params in conn.executed if ' AS rr_over_feed ' in sql]
    get = _fill('get_documents', where_clause='WHERE isDeleted = %s')
    listing = 'isDeleted = %s AND objectId <> %s'
    assert named == [
        (_guarded(get, ROW_COLUMNS), [False, 100, 0]),
        (_guarded(get, ROW_COLUMNS + ('embedding',)), [False, 100, 0]),
        (_guarded(_fill('search_keyword', where_clause='AND isDeleted = %s'), ROW_COLUMNS), ['%fox%', False, 7, 0]),
        (
            _guarded(
                _fill('semantic_search', similarity_operator='<=>', where_clause='WHERE isDeleted = %s'),
                ROW_COLUMNS + ('distance',),
                keep=COSINE_KEEP,
            ),
            ('[1.0,0.0]', False, 3),
        ),
        (
            _guarded(_fill('list_documents', where_clause=listing), ('objectId', 'min', 'count')),
            [False, 'schema', 0, 100],
        ),
        (_guarded(_fill('get_paths', where_clause='isDeleted = FALSE'), ('parent', 'objectId')), [0, 1000]),
    ]
    # list and paths were read whole into libpq's buffer by fetchall on the plain cursor; now on the named one
    assert conn.named == ['rr_vector_rows'] * 6 == conn.named_closed


def test_pg_render_holds_each_row_to_the_cap_alone(pg):
    # A page keeps no row whole, and only its first and last covered chunks can be large: each row is held to the
    # cap by itself (no running total, which would cut a page past many small chunks)
    pg.answers['AS pos_end'] = []
    _call(pg, 'render', collection='docs', objectId='a')
    (conn,) = pg.conns
    (sql,) = [sql for sql, _ in conn.executed if ' AS rr_over_feed ' in sql]
    cap = vector.MAX_RESULT_BYTES
    columns = ('chunk_id', 'len', 'pos_end', 'total', 'content', 'n_rows', 'digest')
    size = ' OPERATOR(pg_catalog.+) '.join(
        f'COALESCE(pg_catalog.octet_length((ROW(rr_src_feed.{c}))::pg_catalog.text)::pg_catalog.int8, 0)'
        for c in columns
    )
    assert sql == (
        'SELECT '
        + ', '.join(
            f'CASE WHEN (rr_row_feed OPERATOR(pg_catalog.<=) {cap}) THEN rr_sized_feed.{c} END AS {c}' for c in columns
        )
        + f', (rr_row_feed OPERATOR(pg_catalog.>) {cap}) AS rr_over_feed FROM (SELECT '
        + ', '.join(f'rr_src_feed.{c}' for c in columns)
        + f', ({size}) AS rr_row_feed FROM ({_fill("render_page")}) AS rr_src_feed OFFSET 0) AS rr_sized_feed'
    )


@pytest.mark.parametrize(
    'metric, score',
    [
        ('cosine', '1::pg_catalog.float8 OPERATOR(pg_catalog.-) distance'),
        ('l2', '1::pg_catalog.float8 OPERATOR(pg_catalog./) (1::pg_catalog.float8 OPERATOR(pg_catalog.+) distance)'),
        ('ip', 'OPERATOR(pg_catalog.-) distance'),
    ],
)
def test_pg_a_search_sends_only_the_rows_it_keeps(pg, metric, score):
    # A row under MIN_SIMILARITY_SCORE was sent and dropped by hit(): the server now leaves it out, so it is
    # neither sent nor counted against the cap; the condition is score_of's, in float8
    _call(pg, 'search', collection='docs', embedding=encode_embedding([1, 0]), metric=metric)
    (conn,) = pg.conns
    (sql,) = [sql for sql, _ in conn.executed if ' AS rr_over_feed ' in sql]
    keep = (
        f"(distance OPERATOR(pg_catalog.<) 'Infinity'::pg_catalog.float8) AND "
        f"(({score}) OPERATOR(pg_catalog.>=) '0.2'::pg_catalog.float8)"
    )
    assert f') AS rr_src_feed WHERE {keep} OFFSET 0) ' in sql
    assert vector._search_keep(metric) == keep


def test_pg_a_get_receives_no_value_past_the_byte_cap(pg, monkeypatch):
    # Failing first: one small row (178 bytes as JSON), then 100 of 600 characters. With a 1000-byte cap and a
    # 100-byte threshold the second fetch asks for (1000 - 180) // 100 = 8 rows: before the guard the server sent
    # eight large ones, 4.8 KB, in that one batch. Under it that fetch returns at once with one large row, then the
    # row that crosses the cap and every row after it as NULLs and the flag (a few bytes each)
    monkeypatch.setattr(vector, 'MAX_RESULT_BYTES', 1000)
    monkeypatch.setattr(vector, 'FETCH_ROW_THRESHOLD', 100)
    pg.answers['ORDER BY objectId'] = [_record(0)] + [_record(i, content='x' * 600) for i in range(1, 101)]
    with pytest.raises(DoorQueryFailure) as failure:
        _call(pg, 'get', collection='docs', limit=None)
    assert failure.value.kind == KIND_OVERFLOW
    (conn,) = pg.conns
    assert [row[-1] for row in conn.served] == [False, False] + [True] * 99
    assert all(row[:-1] == (None,) * len(ROW_COLUMNS) for row in conn.served[2:])
    assert sum(len(_as_text(v)) for row in conn.served for v in row[:-1] if v is not None) <= 1000
    # The reader refuses at the first flagged row and fetches nothing more: the pg_tables answer (one row, on the
    # plain cursor), then two fetches, the cursor closed at once, before the rollback
    assert conn.fetches == [1, 8] and conn.received == 1 + 1 + 8
    assert conn.named_closed == ['rr_vector_rows'] and conn.rollbacks_at_close == [0]
    assert conn.rollbacks == 1 and conn.commits == 0


def test_pg_one_row_over_the_cap_never_reaches_the_door(pg, monkeypatch):
    # A row over the cap by itself arrives as NULLs and the flag, never its values, and
    # so does every row after it; the reader stops at the first
    monkeypatch.setattr(vector, 'MAX_RESULT_BYTES', 1000)
    pg.answers['ORDER BY objectId'] = [_record(0, content='x' * 5000), _record(1)]
    with pytest.raises(DoorQueryFailure) as failure:
        _call(pg, 'get', collection='docs')
    assert failure.value.kind == KIND_OVERFLOW
    (conn,) = pg.conns
    assert conn.served == [(None,) * len(ROW_COLUMNS) + (True,)] * 2
    assert conn.fetches == [1]


def test_pg_a_get_under_the_byte_cap_is_whole_in_order_and_its_flag_is_not_a_column(pg, monkeypatch):
    # The mutation pair of the two above: within the cap every row comes back, in order, keyed as before
    monkeypatch.setattr(vector, 'MAX_RESULT_BYTES', 10_000)
    pg.answers['ORDER BY objectId'] = [_record(i, objectid=f'o{i:02d}') for i in range(5)]
    rows = _call(pg, 'get', collection='docs')['rows']
    assert [row['objectId'] for row in rows] == ['o00', 'o01', 'o02', 'o03', 'o04']
    assert all(set(row) == ROW_FIELDS for row in rows)
    (conn,) = pg.conns
    assert not any(row[-1] for row in conn.served)


def test_pg_a_render_chunk_over_the_cap_is_refused_but_many_small_chunks_are_not(pg, monkeypatch):
    # Per row: 50 one-character chunks (each row about 8 bytes as text, 400 together) pass a 200-byte cap in total
    # and are read whole; one 300-character chunk passes it alone, arrives as NULLs and is refused
    monkeypatch.setattr(vector, 'MAX_RESULT_BYTES', 200)
    pg.answers['AS pos_end'] = [
        {'chunk_id': i, 'len': 1, 'pos_end': i + 1, 'total': 50, 'content': 'a'} for i in range(50)
    ]
    assert _call(pg, 'render', collection='docs', objectId='a')['text'] == 'a' * 50
    pg.answers['AS pos_end'] = [{'chunk_id': 0, 'len': 300, 'pos_end': 300, 'total': 300, 'content': 'x' * 300}]
    with pytest.raises(DoorQueryFailure) as failure:
        _call(pg, 'render', collection='docs', objectId='a')
    assert failure.value.kind == KIND_OVERFLOW
    assert pg.conns[0].served[-1] == (None,) * 7 + (True,)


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


@pytest.mark.parametrize(
    'name, refused', [('pragma_stats', True), ('pragma_docs', False), ('pragma_table_info', False)]
)
def test_the_pragma_rule_is_the_guards_and_holds_on_postgres_too(pg, name, refused):
    # A collection moves between OSS and SaaS unchanged: the same names are refused on Postgres, by the guard's
    # own authorizer (pragma_table_info is a pragma the guard allows, so it is read and allowed)
    pg.answers['pg_tables'] = [(False,)]
    if refused:
        with pytest.raises(DoorRefusal, match='SQLite pragma function'):
            _call(pg, 'ensure', collection=name, dims=3)
        assert not any('CREATE TABLE' in sql for sql, _ in pg.conns[0].executed)
    else:
        assert _call(pg, 'ensure', collection=name, dims=3)['created'] is True


def test_an_existing_postgres_collection_named_as_a_pragma_is_still_ensured(pg):
    # A node may have made it before the door: only a new one is refused
    assert _call(pg, 'ensure', collection='pragma_stats', dims=3, model='m1')['created'] is False


# ==== Postgres: the setup cache ==============================================


def _setup_reads(conn):
    return sum(sql == _fill('setup_record') for sql, _ in conn.executed)


def _control_reads(conn):
    return sum(sql == _fill('control_row') for sql, _ in conn.executed)


def test_pg_a_second_info_within_the_ttl_reads_no_setup_record(pg):
    # setup_record is a sequential scan (no index on objectId), run on every existence check, where
    # the node's check was one pg_tables lookup. Within SETUP_TTL a read takes the facts from the cache
    first = _call(pg, 'info', collection='docs')
    assert _call(pg, 'info', collection='docs') == first
    assert _call(pg, 'info', collection='DOCS') == first
    (conn,) = pg.conns
    assert _setup_reads(conn) == 1
    assert sum('pg_opclass' in sql for sql, _ in conn.executed) == 1
    assert sum('pg_tables' in sql for sql, _ in conn.executed) == 3


def test_pg_the_setup_cache_keeps_one_targets_facts_from_another_targets_collection_of_one_name(pg, monkeypatch):
    # Failing first if SETUPS were keyed by the collection alone: another org's or team's
    # collection of the same name reads its own setup record, and gets its own facts
    first = _call(pg, 'info', collection='docs')
    other = VectorBackend(
        Target(key='team:o:t', kind='team', owner_id='t', org_id='o', dialect='postgresql', url=PG_URL)
    )
    other.answers = dict(DEFAULT_ANSWERS, **{SETUP: [(7, 'm2', 1)], 'SELECT vectorSize, modelName': [(7, 'm2')]})
    other.conns = []

    def connect():
        conn = _Conn(other.answers)
        other.conns.append(conn)
        return conn

    monkeypatch.setattr(other._store, '_connect', connect)
    try:
        second = _call(other, 'info', collection='docs')
        (conn,) = other.conns
        assert _setup_reads(conn) == 1
        assert second != first and (second.get('dims'), second.get('model')) == (7, 'm2')
        # and the first target's facts are still its own
        assert _call(pg, 'info', collection='docs') == first
    finally:
        other.close()


def test_pg_the_setup_cache_expires_after_the_ttl(pg, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(vector.SETUPS, 'clock', lambda: now[0])
    _call(pg, 'info', collection='docs')
    now[0] += vector.SETUP_TTL - 1
    _call(pg, 'info', collection='docs')
    (conn,) = pg.conns
    assert _setup_reads(conn) == 1
    now[0] += 1
    pg.answers[SETUP] = [(3, 'm1', 2)]
    assert _call(pg, 'info', collection='docs')['setupRows'] == 2
    assert _setup_reads(conn) == 2


@pytest.mark.parametrize(
    'change',
    [
        lambda pg: _call(pg, 'ensure', collection='docs', dims=3, model='m1'),
        lambda pg: _call(pg, 'drop', collection='docs'),
    ],
)
def test_pg_ensure_and_drop_forget_the_cached_facts(pg, change):
    pg.answers['UPDATE'] = 0
    pg.answers['DELETE'] = 0
    _call(pg, 'info', collection='docs')
    change(pg)
    _call(pg, 'info', collection='docs')
    (conn,) = pg.conns
    assert _setup_reads(conn) == 2


def test_pg_a_write_of_other_objects_keeps_the_cached_facts(pg):
    # The mutation pair: deleting ordinary objects leaves the setup record, and the cache, alone
    pg.answers['DELETE'] = 0
    _call(pg, 'info', collection='docs')
    _call(pg, 'delete', collection='docs', objectIds=['a'])
    _call(pg, 'info', collection='docs')
    (conn,) = pg.conns
    assert _setup_reads(conn) == 1


def test_pg_a_missing_collection_forgets_its_facts(pg):
    _call(pg, 'info', collection='docs')
    pg.answers['pg_tables'] = [(False,)]
    assert _call(pg, 'info', collection='docs')['exists'] is False
    pg.answers['pg_tables'] = [(True,)]
    _call(pg, 'info', collection='docs')
    (conn,) = pg.conns
    assert _setup_reads(conn) == 2


def test_pg_a_write_outside_a_transaction_reads_the_setup_record_every_call(pg):
    # Two server processes see each other's cache changes only after the TTL, so a write
    # decides "exactly one setup record" from the database, every call, as the node did; a cached read changes nothing
    _call(pg, 'info', collection='docs')
    _call(pg, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0, 0])])
    _call(pg, 'upsert', collection='docs', chunks=[_chunk('a', 1, [0, 1, 0])])
    (conn,) = pg.conns
    assert _control_reads(conn) == 2


def test_pg_slices_of_one_transaction_read_the_setup_record_once(pg):
    _call(pg, 'begin')
    for i in range(3):
        _call(pg, 'upsert', collection='docs', chunks=[_chunk('a', i, [1, 0, 0])])
    (conn,) = pg.conns
    assert _control_reads(conn) == 1
    _call(pg, 'commit')
    # The next transaction (or a write outside one) reads it again
    _call(pg, 'upsert', collection='docs', chunks=[_chunk('a', 3, [1, 0, 0])])
    _call(pg, 'begin')
    _call(pg, 'upsert', collection='docs', chunks=[_chunk('a', 4, [1, 0, 0])])
    _call(pg, 'rollback')
    assert _control_reads(conn) == 3


def test_pg_a_refused_setup_record_is_read_again_by_the_next_slice(pg):
    # A refusal is not remembered: the next slice of the transaction reads the setup record again
    pg.answers['SELECT vectorSize, modelName'] = []
    _call(pg, 'begin')
    for _ in range(2):
        with pytest.raises(DoorRefusal, match='found 0'):
            _call(pg, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0, 0])])
    (conn,) = pg.conns
    assert _control_reads(conn) == 2
    _call(pg, 'rollback')


@pytest.mark.parametrize(
    'refused',
    [{'model': 'm2'}, {'chunks': [_chunk('a', 0, [1, 0, 0], modelName='m2')]}],
    ids=['the call names another model', 'a chunk names another model'],
)
def test_pg_a_slice_refused_after_reading_the_setup_record_has_the_next_slice_read_it_again(pg, refused):
    # A slice refused after it read the setup record is rolled back to its savepoint, which lets go the lock that
    # read took: another process may then drop and recreate the collection with another model, so the next slice
    # reads the setup record again rather than writing on what the refused one learned
    _call(pg, 'begin')
    with pytest.raises(DoorRefusal, match='m2'):
        _call(pg, 'upsert', **{'collection': 'docs', 'chunks': [_chunk('a', 0, [1, 0, 0])], **refused})
    _call(pg, 'upsert', collection='docs', chunks=[_chunk('a', 1, [1, 0, 0])])
    (conn,) = pg.conns
    assert _control_reads(conn) == 2
    _call(pg, 'rollback')


def test_pg_info_inside_a_transaction_keeps_nothing(pg):
    # Facts read inside the handle's transaction may be its own, uncommitted: they are not cached
    _call(pg, 'begin')
    _call(pg, 'info', collection='docs')
    _call(pg, 'rollback')
    _call(pg, 'info', collection='docs')
    (conn,) = pg.conns
    assert _setup_reads(conn) == 2


def test_pg_search_with_iterative_scan(pg):
    pg.answers['pg_opclass'] = [('vector_l2_ops',)]
    # l2 distance 0 (score 1), 1 (score 0.5), 9 (score 0.1: under MIN_SIMILARITY_SCORE)
    pg.answers[' AS distance '] = [_record(i, d) for i, d in enumerate([0.0, 1.0, 9.0])]
    reply = _call(
        pg,
        'search',
        collection='docs',
        embedding=encode_embedding([0.5, -1]),
        limit=2,
        efSearch=80,
        filter=_filter(parent='/p'),
        exactRetryBelow=0.2,
    )
    assert [(row['objectId'], row['distance'], row['score']) for row in reply['rows']] == [
        ('o0', 0.0, 1.0),
        ('o1', 1.0, 0.5),
    ]
    assert set(reply['rows'][0]) == ROW_FIELDS | {'distance', 'score'}
    (conn,) = pg.conns
    sent = conn.statements()
    assert (PG_SQL['set_iterative_scan'], None) in sent
    assert (PG_SQL['set_ef_search'], (80,)) in sent
    # one search: modern pgvector needs only the iterative query
    assert conn.searches() == [
        (
            _fill('semantic_search', similarity_operator='<->', where_clause='WHERE parent = %s AND isDeleted = %s'),
            ('[0.5,-1.0]', '/p', False, 2),
        )
    ]


@pytest.mark.parametrize(
    'opclass,operator', [('vector_cosine_ops', '<=>'), ('vector_l2_ops', '<->'), ('vector_ip_ops', '<#>')]
)
def test_pg_search_operator_follows_the_index_when_no_metric_is_named(pg, opclass, operator):
    pg.answers['pg_opclass'] = [(opclass,)]
    _call(pg, 'search', collection='docs', embedding=encode_embedding([1, 0]))
    (conn,) = pg.conns
    assert conn.searches()[0][0] == _fill(
        'semantic_search', similarity_operator=operator, where_clause='WHERE isDeleted = %s'
    )


@pytest.mark.parametrize('metric,operator', [('cosine', '<=>'), ('l2', '<->'), ('inner_product', '<#>')])
def test_pg_search_metric_argument_picks_the_operator(pg, metric, operator):
    """rocketride_vector's similarity picked the operator at each search, even on an existing collection."""
    pg.answers['pg_opclass'] = [('vector_cosine_ops',)]
    _call(pg, 'search', collection='docs', embedding=encode_embedding([1, 0]), metric=metric)
    (conn,) = pg.conns
    assert conn.searches()[0][0] == _fill(
        'semantic_search', similarity_operator=operator, where_clause='WHERE isDeleted = %s'
    )
    assert not any('pg_opclass' in sql for sql, _ in conn.executed)


@pytest.mark.parametrize(
    'metric,distance,score', [('cosine', 0.25, 0.75), ('l2', 1.0, 0.5), ('inner_product', -3.0, 3.0)]
)
def test_pg_search_scores_as_convert_to_docs(pg, metric, distance, score):
    pg.answers[' AS distance '] = [_record(1, distance)]
    (row,) = _call(pg, 'search', collection='docs', embedding=encode_embedding([1, 0]), metric=metric)['rows']
    assert row['score'] == score


def test_pg_search_min_score_cuts_the_results(pg):
    pg.answers[' AS distance '] = [_record(1, 0.1), _record(2, 0.5), _record(3, 0.75)]
    rows = _call(pg, 'search', collection='docs', embedding=encode_embedding([1, 0]))['rows']
    # 0.25 is over MIN_SIMILARITY_SCORE (0.20); nothing else cuts without minScore
    assert [row['objectId'] for row in rows] == ['o1', 'o2', 'o3']
    rows = _call(pg, 'search', collection='docs', embedding=encode_embedding([1, 0]), minScore=0.5)['rows']
    assert [row['objectId'] for row in rows] == ['o1', 'o2']


def test_pg_search_omits_rows_without_a_distance(pg):
    # A NULL distance: _record's own distance argument cannot also be a field, so the key is set on the record
    no_distance = dict(_record(1), distance=None)
    pg.answers[' AS distance '] = [no_distance, _record(2, float('nan')), _record(3, 0.0)]
    rows = _call(pg, 'search', collection='docs', embedding=encode_embedding([1, 0]))['rows']
    assert [row['objectId'] for row in rows] == ['o3']


def test_pg_empty_filtered_search_is_confirmed_exactly(pg):
    """An empty ANN answer needs exact confirmation (two searches), the second without the index."""
    _call(
        pg,
        'search',
        collection='docs',
        embedding=encode_embedding([1, 0]),
        limit=5,
        filter=_filter(parent='/missing'),
        exactRetryBelow=0.2,
    )
    (conn,) = pg.conns
    where = 'WHERE parent = %s AND isDeleted = %s'
    assert conn.searches() == [
        (_fill('semantic_search', similarity_operator='<=>', where_clause=where), ('[1.0,0.0]', '/missing', False, 5)),
        (
            _fill('semantic_search_exact', similarity_operator='<=>', where_clause=where),
            ('[1.0,0.0]', '/missing', False, 5),
        ),
    ]
    assert 'ORDER BY (distance OPERATOR(pg_catalog.+) 0) LIMIT' in conn.searches()[1][0]
    assert conn.commits == 1 and conn.rollbacks == 0


def test_pg_no_retry_without_exact_retry_below(pg):
    _call(pg, 'search', collection='docs', embedding=encode_embedding([1, 0]), limit=5)
    (conn,) = pg.conns
    assert len(conn.searches()) == 1
    assert PG_SQL['ann_index_exists'] not in [sql for sql, _ in conn.executed]


def test_pg_unindexed_search_does_not_repeat_an_exact_scan(pg):
    pg.answers['ann_index'] = [(False,)]
    _call(pg, 'search', collection='docs', embedding=encode_embedding([1, 0]), limit=5, exactRetryBelow=0.2)
    (conn,) = pg.conns
    assert len(conn.searches()) == 1
    assert (PG_SQL['ann_index_exists'], (pg_relation('docs'),)) in conn.statements()


def test_pg_an_iterative_search_with_a_usable_row_is_not_retried(pg):
    """Fewer qualifying documents than the limit must not cause an exact retry after an iterative scan."""
    pg.answers[' AS distance '] = [_record(1, 0.1)]
    _call(pg, 'search', collection='docs', embedding=encode_embedding([1, 0]), limit=5, exactRetryBelow=0.5)
    (conn,) = pg.conns
    assert len(conn.searches()) == 1


def test_pg_the_retry_threshold_counts_usable_rows(pg):
    """Rows over MIN_SIMILARITY_SCORE but under exactRetryBelow do not count: an iterative scan with none is retried."""
    pg.answers[' AS distance '] = [_record(1, 0.6)]  # score 0.4
    _call(pg, 'search', collection='docs', embedding=encode_embedding([1, 0]), limit=5, exactRetryBelow=0.5)
    (conn,) = pg.conns
    assert len(conn.searches()) == 2


def test_pg_legacy_pgvector_recovers_underfilled_results(pg):
    """Before pgvector 0.8 there is no iterative scan; an underfilled answer is recovered exactly."""
    pg.answers['pg_extension'] = [('0.7.4',)]
    pg.answers[' AS distance '] = [_record(1, 0.1)]
    _call(pg, 'search', collection='docs', embedding=encode_embedding([1, 0]), limit=5, exactRetryBelow=0.2)
    (conn,) = pg.conns
    sent = [sql for sql, _ in conn.statements()]
    assert PG_SQL['set_iterative_scan'] not in sent
    assert sent[-3:] == [
        _fill('semantic_search', similarity_operator='<=>', where_clause='WHERE isDeleted = %s'),
        PG_SQL['ann_index_exists'],
        _fill('semantic_search_exact', similarity_operator='<=>', where_clause='WHERE isDeleted = %s'),
    ]


def test_pg_a_full_answer_is_not_retried_on_legacy_pgvector(pg):
    pg.answers['pg_extension'] = [('0.7.4',)]
    pg.answers[' AS distance '] = [_record(i, 0.0) for i in range(3)]
    _call(pg, 'search', collection='docs', embedding=encode_embedding([1, 0]), limit=3, exactRetryBelow=0.2)
    (conn,) = pg.conns
    assert len(conn.searches()) == 1


def test_pg_the_pgvector_version_is_asked_once_per_connection(pg):
    for _ in range(3):
        _call(pg, 'search', collection='docs', embedding=encode_embedding([1, 0]))
    (conn,) = pg.conns
    assert sum(PG_SQL['pgvector_version'] == sql for sql, _ in conn.executed) == 1


def test_pg_unbounded_search_is_one_exact_query(pg):
    _call(
        pg,
        'search',
        collection='docs',
        embedding=encode_embedding([1, 0]),
        filter=_filter(limit=None, nodeId='other-node'),
        exactRetryBelow=0.2,
    )
    (conn,) = pg.conns
    assert conn.searches() == [
        (
            _fill(
                'semantic_search_exact', similarity_operator='<=>', where_clause='WHERE nodeId = %s AND isDeleted = %s'
            ),
            ('[1.0,0.0]', 'other-node', False, MAX_ROWS + 1),
        )
    ]
    assert PG_SQL['set_iterative_scan'] not in [sql for sql, _ in conn.executed]


def test_pg_a_wide_collection_searches_by_the_ensured_metric(pg):
    pg.answers['pg_opclass'] = []
    pg.answers['SELECT vectorSize, modelName'] = [(3000, '')]
    assert _call(pg, 'ensure', collection='docs', dims=3000, metric='inner_product')['metric'] == 'ip'
    _call(pg, 'search', collection='docs', embedding=encode_embedding([1.0] * 3000))
    (conn,) = pg.conns
    assert ' embedding <#> %s AS distance ' in conn.searches()[0][0]


def test_pg_a_failed_search_rolls_back_and_keeps_the_connection(pg):
    """A dimension mismatch (SQLSTATE 22000) leaves the connection usable and unpinned."""

    def mismatch(sql, params):
        return psycopg2.DataError('different vector dimensions 2 and 32')

    pg.answers[' AS distance '] = mismatch
    with pytest.raises(DoorQueryFailure) as failure:
        _call(pg, 'search', collection='docs', embedding=encode_embedding([1, 0]))
    assert failure.value.kind == KIND_QUERY
    (conn,) = pg.conns
    assert conn.rollbacks == 1 and conn.closed == 0
    pg.answers[' AS distance '] = [_record(1, 0.0)]
    assert len(_call(pg, 'search', collection='docs', embedding=encode_embedding([1, 0]))['rows']) == 1
    assert len(pg.conns) == 1


def test_pg_keyword_list_paths_render_mark_delete(pg):
    pg.answers['DISTINCT ON'] = [('/x', 'k'), (None, 'n')]
    pg.answers['GROUP BY'] = [('a', '/x', 2)]
    pg.answers['COUNT(DISTINCT'] = [(1,)]
    # render_page's answer for the page from offset 1: chunk 1 ('B', ending at 2) and the last (chunk 2, empty)
    pg.answers['AS pos_end'] = [
        {'chunk_id': 1, 'len': 1, 'pos_end': 2, 'total': 2, 'content': 'B', 'n_rows': 3, 'digest': 'd' * 32},
        {'chunk_id': 2, 'len': 0, 'pos_end': 2, 'total': 2, 'content': None, 'n_rows': 3, 'digest': 'd' * 32},
    ]
    pg.answers['UPDATE'] = 4
    pg.answers['DELETE'] = 5
    _call(pg, 'keyword', collection='docs', text='fox', filter=_filter(parent='/x'), limit=7)
    _call(pg, 'keyword', collection='docs', text='fox', limit=None, offset=20)
    assert _call(pg, 'list', collection='docs', parent='/x', deleted=True, offset=2, limit=3) == {
        'items': [{'objectId': 'a', 'parent': '/x', 'chunks': 2}],
        'total': 1,
    }
    assert _call(pg, 'paths', collection='docs', parent='/x', offset=4, limit=5) == {'paths': {'/x': 'k', '': 'n'}}
    assert _call(pg, 'render', collection='docs', objectId='a', offset=1) == {
        'text': 'B',
        'offset': 1,
        'total': 2,
        'next': None,
        'version': '3.' + 'd' * 32,
    }
    assert _call(pg, 'set_deleted', collection='docs', objectIds=['a'], deleted=True) == {'updated': 4}
    assert _call(pg, 'set_deleted', collection='docs', objectIds=['a'], deleted=False) == {'updated': 4}
    assert _call(pg, 'delete', collection='docs', objectIds=['a', 'b']) == {'deleted': 5}
    assert _call(pg, 'drop', collection='docs') == {}
    (conn,) = pg.conns
    sent = [s for s in conn.statements() if 'pg_tables' not in s[0]]
    listing = 'isDeleted = %s AND objectId <> %s AND parent = %s'
    assert sent == [
        (_fill('search_keyword', where_clause='AND parent = %s AND isDeleted = %s'), ['%fox%', '/x', False, 7, 0]),
        (_fill('search_keyword', where_clause='AND isDeleted = %s'), ['%fox%', False, MAX_ROWS + 1, 20]),
        (_fill('list_documents', where_clause=listing), [True, 'schema', '/x', 2, 3]),
        (_fill('count_listed_documents', where_clause=listing), [True, 'schema', '/x']),
        (_fill('get_paths', where_clause='isDeleted = FALSE AND parent = %s'), ['/x', 4, 5]),
        (
            _fill('render_page'),
            (
                1,
                1 + vector.RENDER_PAGE_CHARS,
                'a',
                0,
                vector.RENDER_WINDOW,
                'a',
                0,
                vector.RENDER_WINDOW,
                'a',
                0,
                vector.RENDER_WINDOW,
                1,
                1 + vector.RENDER_PAGE_CHARS,
            ),
        ),
        (_fill('mark_deleted'), (['a'],)),
        (_fill('mark_active'), (['a'],)),
        (_fill('delete_by_object_ids'), (['a', 'b'],)),
        # The drop reads the table's columns first: a table not shaped like a collection is refused
        (PG_SQL['collection_columns'], (pg_relation('docs'),)),
        (_fill('drop_collection'), None),
    ]


def test_pg_listing_without_a_parent_and_paths_without_a_parent(pg):
    pg.answers['GROUP BY'] = []
    pg.answers['COUNT(DISTINCT'] = [(0,)]
    assert _call(pg, 'list', collection='docs') == {'items': [], 'total': 0}
    _call(pg, 'paths', collection='docs')
    (conn,) = pg.conns
    sent = [s for s in conn.statements() if 'pg_tables' not in s[0]]
    assert sent == [
        (_fill('list_documents', where_clause='isDeleted = %s AND objectId <> %s'), [False, 'schema', 0, 100]),
        (_fill('count_listed_documents', where_clause='isDeleted = %s AND objectId <> %s'), [False, 'schema']),
        (_fill('get_paths', where_clause='isDeleted = FALSE'), [0, 1000]),
    ]


def test_pg_upsert_deletes_only_the_objects_whose_chunk_0_it_holds_then_inserts(pg):
    chunks = [_chunk('a', 0, [1, 2, 3]), _chunk('a', 1, [0.5, 0, 0]), _chunk('b', 2, [0, 0, 1])]
    assert _call(pg, 'upsert', collection='docs', chunks=chunks) == {'written': 3}
    (conn,) = pg.conns
    sent = [s for s in conn.statements() if 'pg_tables' not in s[0] and 'vectorSize, modelName FROM' not in s[0]]
    assert sent[0] == (_fill('delete_by_object_ids'), (['a'],))
    assert [values[1] for _, values in sent[1:]] == ['a', 'a', 'b']
    assert [values[-1] for _, values in sent[1:]] == ['[1.0,2.0,3.0]', '[0.5,0.0,0.0]', '[0.0,0.0,1.0]']
    # one unit: one commit
    assert conn.commits == 1
    # a batch with no chunk 0 deletes nothing: an object written over several batches keeps its chunks (#1986)
    deletes = sum(sql == _fill('delete_by_object_ids') for sql, _ in conn.executed)
    _call(pg, 'upsert', collection='docs', chunks=[_chunk('a', 64, [1, 0, 0])])
    assert sum(sql == _fill('delete_by_object_ids') for sql, _ in conn.executed) == deletes == 1


def test_pg_a_failed_insert_rolls_back_the_whole_batch(pg):
    def refuse(sql, params):
        return psycopg2.DataError('NaN not allowed in vector') if params[1] == 'b' else 1

    pg.answers['INSERT INTO'] = refuse
    with pytest.raises(DoorQueryFailure, match='refused'):
        _call(pg, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0, 0]), _chunk('b', 0, [1, 0, 0])])
    (conn,) = pg.conns
    assert conn.commits == 0 and conn.rollbacks == 1 and conn.closed == 0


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


# ==== Postgres: failures =====================================================


def test_pg_a_broken_connection_is_dropped_and_reopened(pg):
    pg.answers['COUNT('] = lambda sql, params: psycopg2.OperationalError('server closed the connection unexpectedly')
    with pytest.raises(DoorQueryFailure) as failure:
        _call(pg, 'info', collection='docs', count=True)
    assert failure.value.kind == KIND_QUERY
    assert 's3cret' not in str(failure.value) and 'pooler.internal' not in str(failure.value)
    first = pg.conns[0]
    assert first.closed == 1 and first.rollbacks == 1
    pg.answers['COUNT('] = [(4,)]
    assert _call(pg, 'info', collection='docs', count=True)['count'] == 4
    assert len(pg.conns) == 2


#: Half a vector operation's time: waits at least this long took its timeout
_HALF = vector.MAX_VECTOR_TIMEOUT / 2


class _WaitedGate(_SettleGate):
    """A gate whose running operation waited in the byte pool's line (memory rule 3), held by ``limit``."""

    def __init__(self, waited, limit='pool'):
        super().__init__()
        self.waited, self.limit, self.begun = waited, limit, 0
        self.budgets = []

    def begin_operation(self, budget=None):
        self.begun += 1
        self.budgets.append(budget)

    def pool_waited(self):
        return self.waited

    def wait_limit(self):
        return self.limit


def _gated(pg, monkeypatch, gate):
    """Every connection of ``pg`` goes through ``gate``."""
    connect = pg._store._connect

    def through_gate():
        conn = connect()
        pg._store._gate = gate
        return conn

    monkeypatch.setattr(pg._store, '_connect', through_gate)


def test_pg_a_timeout_after_the_operations_rows_waited_for_the_pool_is_a_memory_refusal(pg, monkeypatch):
    # memory rule 3: the wait used the operation's time: class memory, kind timeout, the limit that held the wait
    # named, then the door's own timeout words
    gate = _WaitedGate(_HALF, 'org')
    _gated(pg, monkeypatch, gate)
    pg.answers['COUNT('] = lambda sql, params: psycopg2.errors.QueryCanceled(
        'canceling statement due to statement timeout'
    )
    with pytest.raises(DoorQueryFailure) as failure:
        _call(pg, 'info', collection='docs', count=True)
    stopped = vector._timeout_message()
    assert isinstance(failure.value, DoorMemoryFailure) and failure.value.error_class == 'memory'
    assert failure.value.kind == KIND_TIMEOUT
    assert str(failure.value) == waited_words('vector', 'org', stopped), str(failure.value)
    assert str(failure.value).startswith("your organization's share of the server's memory for vector door results")
    # The gate began on the call's own budget: every gate of the call shares it
    assert gate.begun >= 1 and gate.budgets[-1] is pg._store._wait_budget is not None
    # Waits under half the operation's time leave a slow statement's own words and class
    gate.waited = _HALF - 0.1
    with pytest.raises(DoorQueryFailure) as failure:
        _call(pg, 'info', collection='docs', count=True)
    assert not isinstance(failure.value, DoorMemoryFailure) and str(failure.value) == stopped
    # The mutation pair: never waited, the timeout's own words and class
    gate.waited = 0.0
    with pytest.raises(DoorQueryFailure) as failure:
        _call(pg, 'info', collection='docs', count=True)
    assert not isinstance(failure.value, DoorMemoryFailure) and str(failure.value) == stopped


def test_pg_a_timeout_in_a_transaction_after_a_pool_wait_is_aborted_in_the_pools_words(pg, monkeypatch):
    _gated(pg, monkeypatch, _WaitedGate(_HALF, 'owner'))
    _call(pg, 'begin')
    pg.answers['ORDER BY objectId'] = lambda sql, params: psycopg2.errors.QueryCanceled('canceling statement')
    with pytest.raises(DoorQueryFailure) as failure:
        _call(pg, 'get', collection='docs')
    words = str(failure.value)
    assert isinstance(failure.value, DoorMemoryFailure) and failure.value.kind == KIND_ABORTED, repr(failure.value)
    assert words == f'{waited_words("vector", "owner", vector._timeout_message())}; {vector.TRANSACTION_ABORTED_NOW}'
    assert words.startswith("this pipeline's share of the server's memory for vector door results")
    assert pg.in_transaction is True
    _call(pg, 'rollback')


def test_the_vector_waited_words_leave_every_other_failure_as_it_is():
    stopped = vector._timeout_message()
    timeout = DoorQueryFailure(KIND_TIMEOUT, stopped)
    assert vector._waited_failure(timeout, None) is timeout
    refused = DoorMemoryFailure(KIND_TIMEOUT, 'the pool')
    assert vector._waited_failure(refused, 'org') is refused
    query = DoorQueryFailure(KIND_QUERY, 'syntax error')
    assert vector._waited_failure(query, 'org') is query
    interrupted = KeyboardInterrupt()
    assert vector._waited_failure(interrupted, 'org') is interrupted


# ==== The gate's largest message decides the connection's buffer ==============

#: A message past DROP_CONNECTION_AFTER_ROW_BYTES, as the gate counts it (wire bytes)
_LARGE_MESSAGE = 2 * 1024 * 1024 + 7


class _CountedGate(_SettleGate):
    """
    A gate whose libpq received a message of ``largest`` wire bytes (``Gate.largest_message``), over a real pool.

    The gate's own count is pinned against real psycopg2 in test_pg_gate.py; here it stands for a row the door read
    through a plain cursor (``setup``), past a flag, or as a jsonb value its own note counts at 16 bytes.
    """

    def __init__(self, largest):
        super().__init__()
        from ai.egress.doors.memory import DoorMemory, Holder

        self.largest = largest
        self.pool = DoorMemory(256 * 1024 * 1024, 1.0)
        self.holder = Holder('o', person='user/u', owner='team/t')

    def largest_message(self):
        return self.largest

    @property
    def held(self):
        return self.holder.held

    def reserve(self, size, deadline=None):
        return self.pool.try_reserve(self.holder, size)

    def settle(self, kept_reply_bytes):
        super().settle(kept_reply_bytes)
        self.pool.settle(self.holder, kept_reply_bytes)

    def release(self):
        super().release()
        self.pool.release(self.holder)

    def hand_over(self, size):
        from ai.egress.doors.charge import Charge

        moved = self.pool.hand_over(self.holder, size)
        holder = self.holder
        return Charge(self.pool, holder.party, holder.person, holder.owner, moved) if moved > 0 else None


def test_pg_a_message_the_gate_counted_past_the_drop_size_drops_the_connection_outside_a_transaction(pg, monkeypatch):
    # Failing first: the door decided by its own note of the rows it read, and info's setup row (a plain cursor's
    # fetchone, never noted) left a grown buffer on a kept connection, uncounted
    from ai.egress.doors.charge import release_reply

    gate = _CountedGate(_LARGE_MESSAGE)
    _gated(pg, monkeypatch, gate)
    release_reply(_call(pg, 'info', collection='docs'))
    assert pg._store._conn is None and len(pg.conns) == 1
    # The mutation pair: a gate that counted nothing past the size keeps the connection
    gate.largest = 1000
    release_reply(_call(pg, 'info', collection='docs'))
    assert pg._store._conn is pg.conns[-1] and len(pg.conns) == 2
    assert gate.pool.used == 0


def test_pg_a_message_the_gate_counted_past_the_drop_size_is_counted_inside_a_transaction(pg, monkeypatch):
    # Failing first: inside the handle's transaction keep_retained ran only when the door's own note passed the size,
    # so a buffer grown by rows it never noted (a flagged batch's, a plain cursor's) stayed uncounted
    from ai.egress.doors.backend import retained_buffer
    from ai.egress.doors.charge import release_reply

    gate = _CountedGate(_LARGE_MESSAGE)
    _gated(pg, monkeypatch, gate)
    _call(pg, 'begin')
    release_reply(_call(pg, 'get', collection='docs'))
    store = pg._store
    assert store.in_transaction and store._conn is not None
    assert store._retained is not None and store._retained.size == retained_buffer(_LARGE_MESSAGE)
    assert gate.pool.used == store._retained.size
    # The transaction ends with the connection, and the buffer's count with it
    _call(pg, 'rollback')
    assert store._conn is None and store._retained is None and gate.pool.used == 0


def test_pg_a_timeout_keeps_the_connection(pg):
    pg.answers['COUNT('] = lambda sql, params: psycopg2.errors.QueryCanceled(
        'canceling statement due to statement timeout'
    )
    with pytest.raises(DoorQueryFailure) as failure:
        _call(pg, 'info', collection='docs', count=True)
    assert failure.value.kind == KIND_TIMEOUT
    assert pg.conns[0].closed == 0
    pg.answers['COUNT('] = [(1,)]
    _call(pg, 'info', collection='docs', count=True)
    assert len(pg.conns) == 1


def test_pg_a_refused_statement_names_no_statement(pg):
    pg.answers['COUNT('] = lambda sql, params: psycopg2.ProgrammingError(
        'syntax error at or near "SELECT"\nLINE 1: SELECT COUNT(*) FROM docs'
    )
    with pytest.raises(DoorQueryFailure) as failure:
        _call(pg, 'info', collection='docs', count=True)
    assert failure.value.kind == KIND_QUERY
    assert 'SELECT' not in str(failure.value) and 'LINE' not in str(failure.value)
    assert pg.conns[0].closed == 0


def test_pg_connect_failure_names_no_dsn(monkeypatch):
    backend = VectorBackend(
        Target(
            key='k',
            kind='org',
            owner_id='o',
            org_id='o',
            dialect='postgresql',
            url=PG_URL,
            person='user/alice',
            owner='team/t',
        )
    )
    seen = {}

    gates = []

    def gate(dsn, **kwargs):
        opened = vector.open_gate(dsn, **kwargs)
        gates.append((dsn, kwargs, opened))
        return opened

    def refuse(dsn=None, **kwargs):
        seen['dsn'], seen['kwargs'] = dsn, kwargs
        raise psycopg2.OperationalError(f'connection to server at "pooler.internal" failed for {dsn}')

    monkeypatch.setattr(vector, '_open_gate', gate)
    monkeypatch.setattr(psycopg2, 'connect', refuse)
    # A connect or login failure is a DoorConnectFailure, so the listener drops the cached DSN
    with pytest.raises(DoorConnectFailure) as failure:
        _call(backend, 'info', collection='docs')
    assert str(failure.value) == 'could not connect to the vector database' == vector.PG_CONNECT_FAILED
    for leak in ('pooler.internal', '6432', 'tenant', 's3cret'):
        assert leak not in str(failure.value)
    # Through the PostgreSQL gate: the gate got the libpq URL and the door's 3 s, libpq only the gate's
    # loopback and its one-time token; the failed connect closed the gate
    [(dsn, kwargs, opened)] = gates
    assert dsn == PG_URL.replace('postgresql+psycopg2://', 'postgresql://') and kwargs['connect_timeout'] == 3
    # Its reservations count under the target's org, the person the binding acts for and the pipeline's owner
    assert (kwargs['party'], kwargs['person'], kwargs['owner']) == ('o', 'user/alice', 'team/t')
    assert seen['dsn'] is None and seen['kwargs']['host'] == '127.0.0.1' and seen['kwargs']['sslmode'] == 'disable'
    assert 's3cret' not in str(seen['kwargs']) and seen['kwargs']['connect_timeout'] == vector.libpq_timeout(opened)
    backend.close()


def test_a_sqlite_file_that_cannot_be_opened_is_a_connect_failure(tmp_path):
    # A directory is no database file: sqlite3 cannot open it
    backend = VectorBackend(_sqlite_target(tmp_path))
    with pytest.raises(DoorConnectFailure) as failure:
        _call(backend, 'info', collection='docs')
    assert str(failure.value).startswith(vector.SQLITE_OPEN_FAILED)
    assert str(tmp_path) not in str(failure.value)
    backend.close()


def test_close_while_an_operation_runs_closes_after_it(pg):
    def close_midway(sql, params):
        pg.close()
        return [(2,)]

    pg.answers['COUNT('] = close_midway
    assert _call(pg, 'info', collection='docs', count=True)['count'] == 2
    assert pg.conns[0].closed == 1
    with pytest.raises(DoorRefusal, match='closed'):
        _call(pg, 'info', collection='docs')


# ==== Postgres: an explicit isDeleted null ====================================


def test_pg_an_explicit_null_is_deleted_is_inserted_null_and_a_missing_one_false(pg):
    nulled = _chunk('n', 0, [1, 0, 0], isDeleted=None)
    missing = _chunk('m', 0, [1, 0, 0])
    _call(pg, 'upsert', collection='docs', chunks=[nulled, missing])
    (conn,) = pg.conns
    inserts = [values for sql, values in conn.statements() if sql.startswith('INSERT INTO')]
    assert [(values[1], values[5]) for values in inserts] == [('n', None), ('m', False)]
    # the active-only read binds isDeleted = false, which NULL never equals
    _call(pg, 'get', collection='docs')
    assert conn.statements()[-1] == (_fill('get_documents', where_clause='WHERE isDeleted = %s'), [False, 100, 0])


# ==== Postgres: the handle's own transaction ====================================

PG_KEY = 'user:o:u'


def test_pg_operations_in_a_transaction_run_in_savepoints_and_commit_once(pg):
    assert _call(pg, 'begin') == {'inTransaction': True}
    assert pg.in_transaction is True and _slots(PG_KEY) == 1
    _call(pg, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0, 0])])
    _call(pg, 'upsert', collection='docs', chunks=[_chunk('a', 1, [0, 1, 0])])
    _call(pg, 'get', collection='docs')
    (conn,) = pg.conns
    assert conn.commits == 0
    sent = [sql for sql, _ in conn.executed]
    assert sent.count('SAVEPOINT rr_vector_op') == 3 == sent.count('RELEASE SAVEPOINT rr_vector_op')
    assert _call(pg, 'commit') == {'inTransaction': False}
    assert conn.commits == 1 and conn.rollbacks == 0
    assert pg.in_transaction is False and _slots(PG_KEY) == 0


def test_pg_a_refusal_in_a_transaction_undoes_that_operation_alone(pg):
    _call(pg, 'begin')
    _call(pg, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0, 0])])
    with pytest.raises(DoorRefusal, match='vector size'):
        _call(pg, 'upsert', collection='docs', chunks=[_chunk('b', 0, [1, 0])])
    (conn,) = pg.conns
    assert ('ROLLBACK TO SAVEPOINT rr_vector_op', None) in conn.executed
    assert pg.in_transaction is True and conn.rollbacks == 0
    _call(pg, 'rollback')
    assert conn.rollbacks == 1 and conn.commits == 0 and _slots(PG_KEY) == 0


def test_pg_a_database_failure_in_a_transaction_aborts_it(pg):
    _call(pg, 'begin')
    pg.answers['ORDER BY objectId'] = lambda sql, params: psycopg2.DataError('invalid input')
    with pytest.raises(DoorQueryFailure) as failure:
        _call(pg, 'get', collection='docs')
    assert failure.value.kind == KIND_QUERY
    (conn,) = pg.conns
    before = len(conn.executed)
    pg.answers['ORDER BY objectId'] = []
    with pytest.raises(DoorQueryFailure) as failure:
        _call(pg, 'get', collection='docs')
    assert failure.value.kind == KIND_ABORTED
    assert len(conn.executed) == before
    with pytest.raises(DoorQueryFailure) as failure:
        _call(pg, 'commit')
    assert failure.value.kind == KIND_ABORTED_COMMIT
    assert conn.commits == 0 and conn.rollbacks == 1
    assert pg.in_transaction is False and _slots(PG_KEY) == 0


def test_pg_a_timeout_in_a_transaction_is_aborted(pg):
    # Outside a transaction a timeout is 'timeout'; inside, the transaction is aborted and the words say so
    _call(pg, 'begin')
    pg.answers['ORDER BY objectId'] = lambda sql, params: psycopg2.errors.QueryCanceled('canceling statement')
    with pytest.raises(DoorQueryFailure) as failure:
        _call(pg, 'get', collection='docs')
    assert failure.value.kind == KIND_ABORTED
    assert 'MAX_VECTOR_TIMEOUT' in str(failure.value) and 'begin again' in str(failure.value)
    assert pg.in_transaction is True
    _call(pg, 'rollback')
    assert _slots(PG_KEY) == 0


def test_pg_a_lost_connection_in_a_transaction_is_lost_and_gives_the_slot_back(pg):
    _call(pg, 'begin')
    pg.answers['ORDER BY objectId'] = lambda sql, params: psycopg2.OperationalError('server closed the connection')
    with pytest.raises(DoorQueryFailure) as failure:
        _call(pg, 'get', collection='docs')
    assert failure.value.kind == KIND_LOST
    assert pg.conns[0].closed == 1
    assert pg.in_transaction is False and _slots(PG_KEY) == 0
    with pytest.raises(DoorQueryFailure) as failure:
        _call(pg, 'commit')
    assert failure.value.kind == KIND_NO_TRANSACTION


def test_pg_close_ends_the_transaction_and_gives_the_slot_back(pg):
    _call(pg, 'begin')
    _call(pg, 'upsert', collection='docs', chunks=[_chunk('a', 0, [1, 0, 0])])
    pg.close()
    assert pg.conns[0].closed == 1 and pg.conns[0].commits == 0
    assert _slots(PG_KEY) == 0


def test_score_of_and_distances():
    assert vector.score_of(0.25, 'cosine') == 0.75
    assert vector.score_of(1.0, 'l2') == 0.5
    assert vector.score_of(-3.0, 'ip') == 3.0
    d = vector.distances(np.asarray([[1, 0], [0, 0]], dtype='<f4'), np.asarray([1, 0], dtype='<f4'), 'cosine')
    assert d[0] == 0.0 and math.isnan(d[1])


# ==== Live: the byte guard on a real PostgreSQL with pgvector =======================


@pytest.fixture
def live_pgvector():
    """A vector backend on ``RR_TEST_PG_DSN`` with a fresh collection name; skipped without it or without pgvector."""
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN to run the vector door against a live PostgreSQL server')
    from sqlalchemy.engine import make_url

    url = make_url(dsn)
    params = url.translate_connect_args(username='user', database='dbname')
    params.update({key: value for key, value in url.query.items() if isinstance(value, str)})
    admin = psycopg2.connect(**params)
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
        if cur.fetchone() is None:
            admin.close()
            pytest.skip('The live PostgreSQL server has no pgvector extension')
    collection = f'rr_live_{uuid4().hex[:12]}'
    backend = VectorBackend(
        Target(key=f'live:{collection}', kind='org', owner_id='org-1', org_id='org-1', dialect='postgresql', url=dsn)
    )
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


def test_live_pgvector_every_read_keeps_its_order_and_its_columns_through_the_guard(live_pgvector):
    # The guard wraps each read in subqueries and a window: the rows still come in the statement's ORDER BY, keyed
    # by the names Postgres reports (list_documents's MIN(parent) and COUNT(*) as min and count among them)
    backend, _, collection = live_pgvector
    _live_seed(backend, collection)
    names = [f'o{i:02d}' for i in range(12)]
    rows = _call(backend, 'get', collection=collection)['rows']
    assert [row['objectId'] for row in rows] == names and set(rows[0]) == ROW_FIELDS
    with_embeddings = _call(backend, 'get', collection=collection, withEmbeddings=True)['rows']
    assert decode_embedding(with_embeddings[3]['embedding']).tolist() == pytest.approx([1.0, 0.3])
    # an exact search, ORDER BY distance: nearest [1, 0] first
    hits = _call(backend, 'search', collection=collection, embedding=encode_embedding([1, 0]), limit=None)['rows']
    assert [hit['objectId'] for hit in hits] == names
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


def test_live_pgvector_keeps_a_descending_order_through_the_guard(live_pgvector):
    # The window has no ORDER BY of its own and adds no sort: an ORDER BY ... DESC inside holds
    backend, admin, collection = live_pgvector
    _live_seed(backend, collection, count=6)
    inner = f'SELECT objectId, content FROM {collection} WHERE isDeleted = false ORDER BY objectId DESC'
    with admin.cursor() as cur:
        cur.execute(vector.byte_guard(inner, ('objectId', 'content'), 'live', cap=10**6))
        rows = cur.fetchall()
    assert rows == [(f'o{i:02d}', f'c{i}', False) for i in range(5, -1, -1)]


def test_live_pgvector_sends_no_value_past_the_row_that_crosses_the_cap(live_pgvector, monkeypatch):
    # The server itself: each row is 3 + 100 bytes as text, so the third passes 250. Two rows are sent whole, the
    # third and the three after it as NULLs and the flag
    backend, admin, collection = live_pgvector
    _live_seed(backend, collection, count=6, content='x' * 100)
    statement = vector.byte_guard(
        _fill('get_documents', collection=collection, where_clause='WHERE isDeleted = %s'),
        ('objectId', 'content'),
        'live',
        cap=250,
    )
    with admin.cursor() as cur:
        cur.execute(statement, [False, 100, 0])
        rows = cur.fetchall()
    assert rows == [('o00', 'x' * 100, False), ('o01', 'x' * 100, False)] + [(None, None, True)] * 4
    # One row over the cap alone is sent as NULLs too, never its value
    with admin.cursor() as cur:
        cur.execute(
            statement.replace('OPERATOR(pg_catalog.<=) 250)', 'OPERATOR(pg_catalog.<=) 50)').replace(
                'OPERATOR(pg_catalog.>) 250)', 'OPERATOR(pg_catalog.>) 50)'
            ),
            [False, 100, 0],
        )
        assert cur.fetchall() == [(None, None, True)] * 6
    # Through the door the read is refused at that row
    monkeypatch.setattr(vector, 'MAX_RESULT_BYTES', 250)
    with pytest.raises(DoorQueryFailure) as failure:
        _call(backend, 'get', collection=collection)
    assert failure.value.kind == KIND_OVERFLOW


def _pg_stored(admin):
    def stored(sql):
        with admin.cursor() as cur:
            cur.execute(sql)
            return cur.fetchall() if cur.description else []

    return stored


def _pg_writer(collection):
    """Another backend on the live database: another writer, on its own connection."""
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
    # On PostgreSQL an id is taken at INSERT, not at COMMIT. Staged with the door's own handle transaction: writer A
    # (a second backend) begins, replaces object a (its delete, and its new rows' INSERT, which takes their ids now)
    # and holds the transaction open; writer B (a third backend) appends to a and commits, taking higher ids. The
    # reader reads page one, then A commits, and the reader asks for page two with page one's version
    backend, admin, collection = live_pgvector
    _version_seed(backend, collection)
    a, b = _pg_writer(collection), _pg_writer(collection)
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
        # What the reader's snapshot holds: the old rows and B's appended one (A's are not committed)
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
    # for chunk 1 and holds its transaction open; B writes chunks 0 and 1 (two ids) and commits; C replaces B's rows
    # with chunk 0 (one id) and holds its transaction open; D appends chunk 2 (one id) and commits. Page one sees B's
    # and D's rows; once A and C commit, page two sees A's, C's and D's: with ids 2 to 6, {3, 4, 6} then {2, 5, 6},
    # both of highest id 6, count 3 and id sum 13, and of other text. Failing first: the version was those three
    # numbers, so page two passed and the read joined 'abc' to 'XYZghi'
    backend, admin, collection = live_pgvector
    stored = _pg_stored(admin)
    _call(backend, 'ensure', collection=collection, dims=2)
    writers = a, b, c, d = [_pg_writer(collection) for _ in range(4)]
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
        # The schedule reproduces what the version of the ids alone could not tell apart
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


def test_live_pgvector_a_stale_version_over_the_byte_cap_is_refused_as_changed(live_pgvector, monkeypatch):
    # The same case on PostgreSQL, where the byte cap is the server's guard around the page statement
    backend, admin, collection = live_pgvector
    _check_stale_version_over_the_byte_cap_is_refused_as_changed(
        backend, collection, _pg_stored(admin), monkeypatch, capped=True
    )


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
    # PostgreSQL's SUM of a bigint never overflowed; held here too, beside SQLite's case, with no version asked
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


@pytest.fixture
def live_pg_store(monkeypatch):
    """The Postgres store on ``RR_TEST_PG_DSN``, its statement bound 5 s; skipped without it (no extension needed)."""
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN to run the vector store against a live PostgreSQL server')
    monkeypatch.setattr(vector, 'MAX_VECTOR_TIMEOUT', 5.0)
    store = vector._PgStore(dsn)
    try:
        yield store
    finally:
        store.drop_connection()


def test_live_postgres_a_read_over_the_cap_answers_overflow_at_once_not_timeout(live_pg_store, monkeypatch):
    # A billion streamed rows of about 103 bytes as text; the running total crosses the 1000-byte
    # cap at row 10. The reader keeps none (as a search drops the rows it leaves out), so each FETCH asks for
    # (1000 - 2) // 200 = 4 rows after the first, and the fourth FETCH (rows 10 to 13) holds the crossing. With the
    # old WHERE on the
    # running total no row after 10 passed it, and that FETCH read the rest of the billion looking for rows 11 to
    # 13, until the 5 s statement timeout answered "timeout". Now they come as NULLs and the flag, the FETCH
    # returns at once, the reader refuses row 10, and the cursor is closed
    monkeypatch.setattr(vector, 'MAX_RESULT_BYTES', 1000)
    monkeypatch.setattr(vector, 'FETCH_ROW_THRESHOLD', 200)
    inner = (
        "SELECT pg_catalog.repeat('x', 100) || s.g::pg_catalog.text AS v "
        'FROM (SELECT pg_catalog.generate_series(1, 1000000000) AS g) AS s'
    )
    store = live_pg_store
    started = time.monotonic()
    with pytest.raises(DoorQueryFailure) as failure:
        with store.transaction(write=False) as cur:
            budget = vector._Budget(count_rows=False)
            for _ in store.stream(cur, inner, None, budget, vector._Shape(('v',))):
                pass
    assert failure.value.kind == KIND_OVERFLOW
    assert time.monotonic() - started < 4
    assert budget.read == 9


def test_live_pgvector_a_search_never_sends_a_row_it_leaves_out(live_pgvector):
    # A row scoring under MIN_SIMILARITY_SCORE (cosine distance 2 from [1, 0]) is left on the server by the keep
    # condition; without it (the mutation pair) the same statement sends it
    backend, admin, collection = live_pgvector
    _live_seed(backend, collection, count=3)
    _call(backend, 'upsert', collection=collection, chunks=[_chunk('far', 0, [-1.0, 0.0])])
    search = _fill(
        'semantic_search_exact', collection=collection, similarity_operator='<=>', where_clause='WHERE isDeleted = %s'
    )
    params = ('[1.0,0.0]', False, 100)
    with admin.cursor() as cur:
        cur.execute(
            vector.byte_guard(search, ('objectId',), 'live', cap=10**6, keep=vector._search_keep('cosine')), params
        )
        kept = [row[0] for row in cur.fetchall()]
        cur.execute(vector.byte_guard(search, ('objectId',), 'live', cap=10**6), params)
        sent = [row[0] for row in cur.fetchall()]
    assert kept == ['o00', 'o01', 'o02'] and sent == ['o00', 'o01', 'o02', 'far']
    hits = _call(backend, 'search', collection=collection, embedding=encode_embedding([1, 0]), limit=None)['rows']
    assert [hit['objectId'] for hit in hits] == ['o00', 'o01', 'o02']


def test_a_missing_pgvector_says_what_is_missing_and_where_it_is_fixed():
    # There is no Test at validate, so the first use at run time names the missing extension, not the
    # server's bare sentence; the pair: any other refusal is the server's primary message as before
    from types import SimpleNamespace

    from ai.egress.doors import vector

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


# ==== A connection that received a large row is dropped (libpq's input buffer) ==================

#: One chunk's content past DROP_CONNECTION_AFTER_ROW_BYTES: its row arrives as one protocol message.
_LARGE_CONTENT = 'x' * 2_000_000


def test_live_pgvector_a_connection_that_received_a_large_row_is_dropped_and_the_next_read_is_a_first_ones(
    live_pgvector,
):
    from ai.egress.doors.charge import release_reply

    backend, _, collection = live_pgvector
    _live_seed(backend, collection, count=1, content=_LARGE_CONTENT)
    store = backend._store
    # A small read keeps the connection
    listed = _call(backend, 'list', collection=collection)
    release_reply(listed)
    kept = store._conn
    assert kept is not None
    # The large row, answered: the connection goes at the operation's end
    body = _call(backend, 'get', collection=collection)
    assert len(body['rows'][0]['content']) == len(_LARGE_CONTENT)
    release_reply(body)
    assert store._conn is None and kept.closed
    # The next operation reconnects as a first one does: the same answer as a fresh handle's
    after = _call(backend, 'list', collection=collection)
    fresh_backend = VectorBackend(
        Target(
            key=f'live:{collection}:fresh',
            kind='org',
            owner_id='org-1',
            org_id='org-1',
            dialect='postgresql',
            url=os.environ['RR_TEST_PG_DSN'],
        )
    )
    try:
        fresh = _call(fresh_backend, 'list', collection=collection)
        assert dict(after) == dict(fresh)
        release_reply(fresh)
    finally:
        fresh_backend.close()
    release_reply(after)
    assert store._conn is not None and store._conn is not kept


def test_live_pgvector_inside_a_transaction_the_buffer_stays_counted_and_the_connection_goes_at_its_end(
    live_pgvector,
):
    from ai.egress.doors.backend import retained_buffer
    from ai.egress.doors.charge import release_reply
    from ai.egress.doors.memory import MEMORY

    backend, _, collection = live_pgvector
    _live_seed(backend, collection, count=1, content=_LARGE_CONTENT)
    store = backend._store
    before = MEMORY.used
    _call(backend, 'begin')
    body = _call(backend, 'get', collection=collection)
    release_reply(body)
    # The transaction holds the connection: kept, its grown buffer counted until the transaction ends
    assert store.in_transaction and store._conn is not None
    assert store._retained is not None and store._retained.size >= retained_buffer(len(_LARGE_CONTENT))
    assert MEMORY.used - before >= store._retained.size
    # A second large read is the same buffer: counted once, at its largest
    size = store._retained.size
    release_reply(_call(backend, 'get', collection=collection))
    assert store._retained.size == size
    conn = store._conn
    _call(backend, 'commit')
    assert store._conn is None and conn.closed and store._retained is None
    assert MEMORY.used == before


def test_live_pgvector_a_large_row_the_door_refused_drops_its_connection_too(live_pgvector, monkeypatch):
    from ai.egress.doors.charge import release_reply

    backend, _, collection = live_pgvector
    _live_seed(backend, collection, count=1, content=_LARGE_CONTENT)
    store = backend._store
    release_reply(_call(backend, 'list', collection=collection))
    kept = store._conn

    def refuse(self, values):
        raise DoorQueryFailure(KIND_OVERFLOW, 'refused after libpq received the row')

    monkeypatch.setattr(vector._Budget, 'saw', refuse)
    with pytest.raises(DoorQueryFailure):
        _call(backend, 'get', collection=collection)
    monkeypatch.undo()
    assert store._conn is None and kept.closed
    release_reply(_call(backend, 'list', collection=collection))


def test_live_pgvector_a_failed_reconnect_after_a_drop_is_the_connect_failure_and_the_handle_retries(
    live_pgvector, monkeypatch
):
    from ai.egress.doors.charge import release_reply

    backend, _, collection = live_pgvector
    _live_seed(backend, collection, count=1, content=_LARGE_CONTENT)
    release_reply(_call(backend, 'get', collection=collection))
    assert backend._store._conn is None

    def refused(*args, **kwargs):
        raise DoorConnectFailure('connection refused')

    monkeypatch.setattr(vector, '_open_gate', refused)
    with pytest.raises(DoorConnectFailure) as failed:
        _call(backend, 'list', collection=collection)
    assert str(failed.value) == vector.PG_CONNECT_FAILED
    monkeypatch.undo()
    listed = _call(backend, 'list', collection=collection)
    assert listed['total'] == 1
    release_reply(listed)


@pytest.mark.parametrize('refused', [False, True], ids=['answered', 'refused'])
def test_live_pgvector_a_buffer_the_pool_cannot_count_ends_the_transaction_with_its_connection(
    live_pgvector, monkeypatch, refused
):
    from ai.egress.doors.charge import release_reply
    from ai.egress.doors.graph import PoolWaitFailure

    backend, _, collection = live_pgvector
    _live_seed(backend, collection, count=1, content=_LARGE_CONTENT)
    store = backend._store
    _call(backend, 'begin')

    def full(self):
        raise PoolWaitFailure(KIND_TIMEOUT, 'the pool is full; its connection was closed, which ended the transaction')

    def refuse(self, values):
        raise DoorQueryFailure(KIND_OVERFLOW, 'refused after libpq received the row')

    monkeypatch.setattr(type(store), 'keep_retained', full)
    if refused:
        monkeypatch.setattr(vector._Budget, 'saw', refuse)
    # The transaction ended with the connection and nothing of it was committed: not_committed, never a timeout,
    # which the node would ask again inside a transaction that is gone
    with pytest.raises(DoorMemoryFailure) as ended:
        _call(backend, 'get', collection=collection)
    monkeypatch.undo()
    assert ended.value.kind == KIND_NOT_COMMITTED and vector.CANCELLED_IN_TRANSACTION in str(ended.value)
    # Not left uncounted: the connection went, and the transaction with it, its slot given back
    assert store._conn is None and not store.in_transaction and _slots(store._slot_key) == 0
    with pytest.raises(DoorQueryFailure) as told:
        _call(backend, 'commit')
    assert told.value.kind == KIND_NO_TRANSACTION
    release_reply(_call(backend, 'list', collection=collection))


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
    rows = vector._PgStore.rows

    def record(self, cur, statement, *rest, **named):
        seen.append(statement)
        return rows(self, cur, statement, *rest, **named)

    monkeypatch.setattr(vector._PgStore, 'rows', record)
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
