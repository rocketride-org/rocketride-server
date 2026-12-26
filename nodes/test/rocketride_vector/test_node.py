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
The RocketRide cloud vector store node on the vector door.

The node's Store is a DocumentStoreBase whose primitives are calls on the
instance's vector door (``self.vector.scope(<config scope>)``), one Store per
instance; the IGlobal holds configuration only. rocketlib's NodeVector is
stood in by ``FakeVector``: it records every call with its arguments and keeps
its collections in memory with the backend's rules (a batch holding an
object's chunk 0 replaces that object; ``isDeleted=True`` in a filter reads
both states and anything else reads only rows whose isDeleted is FALSE, so a
NULL is never active; ``info.count`` counts the setup rows, as the table does,
and only when asked; an upsert over 25,000 chunks or the door's request limit is
refused, and so is one to an absent collection; every read, delete and mark
of an absent collection answers empty, as vector.py's do), so the store base's
lanes and tools run end to end over it.
"""

import json
import math
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import numpy as np
import pytest
import rocketlib

from ai.common import door_scope_words
from rocketlib.config import ConfigError, resolveConfig

from ai.common.schema import Doc, DocFilter, DocMetadata, Question, QuestionText, QuestionType
from ai.common.store import StoreInstanceBase
import ai.common.store.document_store as document_store
from ai.common.store.pgvector_store import MIN_SIMILARITY_SCORE
from ai.doors.backend import MAX_REQUEST_BYTES
from rocketlib.doors import _chunk_out

import nodes.rocketride_vector.IValidator as validator
import nodes.rocketride_vector.rocketride_vector as driver
from nodes.rocketride_vector.IGlobal import IGlobal
from nodes.rocketride_vector.IInstance import IInstance
from nodes.rocketride_vector.rocketride_vector import CHUNK_FIELDS, Store

_NODE_DIR = Path(driver.__file__).resolve().parent

# A call's settings as the resolver serves them: every key, the shipped defaults.
SETTINGS = {
    'collection': 'docs',
    'score': 0.5,
    'similarity': 'cosine',
    'hnsw_m': 16,
    'hnsw_ef_construction': 64,
    'scope': '@org',
    'serverName': 'rrvector',
    'expose_tools': True,
    'allow_write': True,
}


# ---- the stand-in door ------------------------------------------------------------


class RequestTooLarge(ValueError):
    """The door's refusal of a request over MAX_REQUEST_BYTES (ai.doors.service REQUEST_TOO_LARGE)."""


class FakeVector:
    """A NodeVector stand-in: every call recorded, collections kept in memory."""

    # The server's bounds on one upsert: vector.py MAX_UPSERT_CHUNKS and the request limit (backend.py MAX_REQUEST_BYTES)
    max_chunks = 25_000
    max_bytes = MAX_REQUEST_BYTES

    def __init__(self):
        """Start with no collections and no calls."""
        self.calls: List[tuple] = []
        self.scopes: List[str] = []
        self.collections: Dict[str, Dict[str, Any]] = {}
        # The rows each collection held at begin, while a transaction is open
        self._snapshot: Dict[str, List[Dict[str, Any]]] | None = None

    # ---- the recording -----------------------------------------------------------

    def _log(self, name: str, *args: Any, **kwargs: Any) -> None:
        self.calls.append((name, args, kwargs))

    def names(self) -> List[str]:
        """The operations called, in order."""
        return [name for name, _, _ in self.calls]

    def last(self, name: str) -> tuple:
        """The arguments of the last call of one operation."""
        return [(args, kwargs) for op, args, kwargs in self.calls if op == name][-1]

    # ---- the scope accessor ------------------------------------------------------

    def scope(self, word):
        """Record the scope word and return this door (one fake serves every scope)."""
        self.scopes.append(word)
        return self

    # ---- the backend's rules -----------------------------------------------------

    def _rows(self, collection: str) -> List[Dict[str, Any]]:
        # An absent collection holds no rows: the server's search, keyword, get, list, paths, render,
        # delete and set_deleted each answer it empty (ai.doors.vector, store.exists first)
        held = self.collections.get(collection)
        return [] if held is None else held['rows']

    @staticmethod
    def _match(row: Dict[str, Any], flt: Dict[str, Any] | None) -> bool:
        """The filter rules the psycopg2 driver's _convertFilter applied."""
        f = flt or {}
        if f.get('nodeId') is not None and row['nodeId'] != f['nodeId']:
            return False
        if f.get('isTable') is not None and row['isTable'] != f['isTable']:
            return False
        if f.get('tableIds') is not None and row['tableId'] not in f['tableIds']:
            return False
        if f.get('parent') is not None and row['parent'] != f['parent']:
            return False
        if f.get('objectIds') is not None and row['objectId'] not in f['objectIds']:
            return False
        # isDeleted = FALSE, as SQL reads it: a NULL row is not active either
        if not f.get('isDeleted') and row['isDeleted'] is not False:
            return False
        if f.get('chunkIds') is not None and row['chunkId'] not in f['chunkIds']:
            return False
        return True

    @staticmethod
    def _out(row: Dict[str, Any], with_embeddings: bool = False, **extra: Any) -> Dict[str, Any]:
        """A row as the door returns it: the embedding only when asked for."""
        out = {**row, **extra}
        if not with_embeddings:
            out.pop('embedding', None)
        return out

    @staticmethod
    def wire_bytes(chunks: List[Dict[str, Any]]) -> int:
        """An upsert's arguments as the server measures a request (ai.doors.service ``answer``, step 1).

        The chunks are packed as ``NodeVector.upsert`` packs them, and the JSON is written as the server writes it
        (``json.dumps(arguments, default=str)``), so a slice this passes is one the door takes.
        """
        arguments = {'correlationId': '', 'collection': 'docs', 'chunks': [_chunk_out(chunk) for chunk in chunks]}
        return len(json.dumps(arguments, default=str))

    # ---- NodeVector ---------------------------------------------------------------

    @property
    def in_transaction(self):
        return self._snapshot is not None

    def begin(self):
        """Open the door's transaction: every op until commit or rollback runs inside it."""
        self._log('begin')
        if self._snapshot is not None:
            raise ValueError('a transaction is already open')
        self._snapshot = {name: list(held['rows']) for name, held in self.collections.items()}

    def commit(self):
        self._log('commit')
        self._snapshot = None

    def rollback(self):
        """Put every collection's rows back as they were at begin."""
        self._log('rollback')
        for name, rows in (self._snapshot or {}).items():
            self.collections[name]['rows'] = rows
        self._snapshot = None

    def ensure(self, collection, *, dims, metric='cosine', model='', index=None, **keywords):
        self._log('ensure', collection, dims=dims, metric=metric, model=model, index=index, **keywords)
        existing = self.collections.get(collection)
        if existing is not None:
            if existing['dims'] != dims or existing['model'] != model:
                raise RuntimeError(f'{collection} holds {existing["dims"]} dims of {existing["model"]}')
            return {
                'created': False,
                'dims': existing['dims'],
                'metric': existing['metric'],
                'model': existing['model'],
            }
        self.collections[collection] = {'dims': dims, 'metric': metric, 'model': model, 'index': index, 'rows': []}
        return {'created': True, 'dims': dims, 'metric': metric, 'model': model}

    def info(self, collection, *, count=False):
        # A collection's 'setupRows' (default 1) is how many setup records the table holds; with none
        # the backend has no dims or model to report, with several it reports the first one's
        self._log('info', collection, count=count)
        held = self.collections.get(collection)
        if held is None:
            info = {'exists': False, 'dims': 0, 'model': '', 'setupRows': 0}
            return {**info, 'count': 0} if count else info
        setup = held.get('setupRows', 1)
        info = {
            'exists': True,
            'dims': held['dims'] if setup else 0,
            'model': held['model'] if setup else '',
            'setupRows': setup,
        }
        # The table also holds the setup rows: count them, as COUNT(*) did
        return {**info, 'count': len(held['rows']) + setup} if count else info

    def upsert(self, collection, chunks, *, model=None):
        self._log('upsert', collection, chunks, model=model)
        if len(chunks) > self.max_chunks:
            raise ValueError(f'chunks holds {len(chunks)}; one upsert takes at most {self.max_chunks}')
        if self.wire_bytes(chunks) > self.max_bytes:
            raise RequestTooLarge(f'this request is larger than {self.max_bytes} bytes')
        if collection not in self.collections:
            raise RuntimeError(f'the collection {collection} does not exist; ensure it first')
        # A named model is checked against the collection's, as the server checks it
        have = self.collections[collection]['model']
        if model is not None and model != have:
            raise RuntimeError(f'The collection uses {have} but the document was encoded with {model}')
        rows = self._rows(collection)
        replaced = {chunk['objectId'] for chunk in chunks if chunk['chunkId'] == 0}
        rows[:] = [row for row in rows if row['objectId'] not in replaced]
        for chunk in chunks:
            # A chunk without isDeleted is written live (the backend's default); one that carries
            # it is stored as given, a None as NULL, as the psycopg2 driver stored it. The
            # embedding is kept as sent (a large batch shares one numpy array across its chunks).
            rows.append({**chunk, 'isDeleted': chunk.get('isDeleted', False)})
        return {'written': len(chunks)}

    def search(
        self,
        collection,
        embedding,
        *,
        limit=10,
        filter=None,
        min_score=None,
        ef_search=None,
        metric=None,
        exact_retry_below=None,
        with_embeddings=False,
    ):
        # Ranks by cosine whatever the metric: the tests check what the node sends, not the backend's ranking
        self._log(
            'search',
            collection,
            embedding,
            limit=limit,
            filter=filter,
            min_score=min_score,
            ef_search=ef_search,
            metric=metric,
            exact_retry_below=exact_retry_below,
            with_embeddings=with_embeddings,
        )
        query = [float(x) for x in embedding]
        found = []
        for row in self._rows(collection):
            if not self._match(row, filter):
                continue
            dot = sum(a * b for a, b in zip(query, row['embedding']))
            norm = math.sqrt(sum(a * a for a in query)) * math.sqrt(sum(b * b for b in row['embedding']))
            score = dot / norm if norm else 0.0
            if min_score is None or score >= min_score:
                found.append(self._out(row, with_embeddings, score=score))
        found.sort(key=lambda row: -row['score'])
        return found if limit is None else found[:limit]

    def hybrid(
        self,
        collection,
        text,
        embedding,
        *,
        limit=10,
        filter=None,
        min_score=None,
        ef_search=None,
        metric=None,
        with_embeddings=False,
        **named,
    ):
        # The filtered rows, newest first, each with a merged score: the tests check what the node sends and keeps,
        # not the backend's ranking. ``named``: the arguments a call names only when it needs them (ranking)
        self._log(
            'hybrid',
            collection,
            text,
            embedding,
            limit=limit,
            filter=filter,
            min_score=min_score,
            ef_search=ef_search,
            metric=metric,
            with_embeddings=with_embeddings,
            **named,
        )
        # The first row is also the nearest, with its similarity score
        found = [row for row in reversed(self._rows(collection)) if self._match(row, filter)][:limit]
        return [
            dict(
                self._out(row, with_embeddings, score=1 / (61 + rank)),
                keywordRank=rank + 1,
                meaningRank=1 if rank == 0 else None,
                meaningScore=0.75 if rank == 0 else None,
            )
            for rank, row in enumerate(found)
        ]

    def keyword(self, collection, text, *, limit=10, filter=None, with_embeddings=False):
        self._log('keyword', collection, text, limit=limit, filter=filter, with_embeddings=with_embeddings)
        found = [
            self._out(row, with_embeddings)
            for row in self._rows(collection)
            if self._match(row, filter) and text in row['content']
        ]
        return found if limit is None else found[:limit]

    def get(self, collection, *, filter=None, limit=100, offset=0, with_embeddings=False):
        self._log('get', collection, filter=filter, limit=limit, offset=offset, with_embeddings=with_embeddings)
        rows = sorted(
            (row for row in self._rows(collection) if self._match(row, filter)),
            key=lambda row: (row['objectId'], row['chunkId']),
        )
        rows = rows[offset:]
        return [self._out(row, with_embeddings) for row in (rows if limit is None else rows[:limit])]

    def delete(self, collection, object_ids):
        self._log('delete', collection, object_ids)
        rows = self._rows(collection)
        before = len(rows)
        rows[:] = [row for row in rows if row['objectId'] not in object_ids]
        return {'deleted': before - len(rows)}

    def set_deleted(self, collection, object_ids, deleted):
        self._log('set_deleted', collection, object_ids, deleted)
        updated = 0
        for row in self._rows(collection):
            if row['objectId'] in object_ids:
                row['isDeleted'] = deleted
                updated += 1
        return {'updated': updated}

    def list(self, collection, *, parent=None, deleted=False, offset=0, limit=100, after=None, path_prefix=None):
        # Recorded only when given, as a listing by offset alone asks for neither
        paging = {'after': after, 'path_prefix': path_prefix}
        paging = {key: value for key, value in paging.items() if value is not None}
        self._log('list', collection, parent=parent, deleted=deleted, offset=offset, limit=limit, **paging)
        docs: Dict[str, Dict[str, Any]] = {}
        for row in self._rows(collection):
            if row['isDeleted'] != deleted or (parent is not None and row['parent'] != parent):
                continue
            if not row['parent'].startswith(path_prefix or ''):
                continue
            item = docs.setdefault(row['objectId'], {'objectId': row['objectId'], 'parent': row['parent'], 'chunks': 0})
            item['parent'] = min(item['parent'], row['parent'])
            item['chunks'] += 1
        items = [docs[key] for key in sorted(docs)]
        rest = [item for item in items if item['objectId'] > (after or '')]
        return {'items': rest[offset : offset + limit], 'total': len(items)}

    def paths(self, collection, *, parent=None, offset=0, limit=1000):
        self._log('paths', collection, parent=parent, offset=offset, limit=limit)
        first: Dict[str, str] = {}
        for row in sorted(self._rows(collection), key=lambda row: (row['parent'], row['objectId'])):
            if row['isDeleted'] is not False or (parent is not None and row['parent'] != parent):
                continue
            first.setdefault(row['parent'], row['objectId'])
        keys = sorted(first)[offset : offset + limit]
        return {key: first[key] for key in keys}

    def render(self, collection, object_id):
        self._log('render', collection, object_id)
        rows = sorted(
            (row for row in self._rows(collection) if row['objectId'] == object_id), key=lambda r: r['chunkId']
        )
        return ''.join(row['content'] for row in rows)

    def drop(self, collection):
        self._log('drop', collection)
        self.collections.pop(collection, None)

    def close(self):
        self._log('close')


# ---- helpers -----------------------------------------------------------------------


def _doc(object_id: str, embedding, chunk_id: int = 0, parent: str = '/', model: str = 'test-model', **meta) -> Doc:
    """One chunk as the documents lane hands it to the store."""
    # A producer's metadata (DocMetadata(pInstance)) says isDeleted=False unless a test says otherwise
    meta.setdefault('isDeleted', False)
    doc = Doc(
        page_content=f'document {object_id} chunk {chunk_id}',
        metadata=DocMetadata(objectId=object_id, chunkId=chunk_id, nodeId='n1', parent=parent, **meta),
    )
    doc.embedding = embedding
    doc.embedding_model = model
    return doc


def _unit(*values: float) -> List[float]:
    norm = math.sqrt(sum(v * v for v in values))
    return [v / norm for v in values]


@pytest.fixture
def door() -> FakeVector:
    return FakeVector()


@pytest.fixture
def warnings(monkeypatch) -> List[str]:
    """The driver's warnings, captured."""
    seen: List[str] = []
    monkeypatch.setattr(driver, 'warning', seen.append)
    return seen


class _Instance(IInstance):
    """The node's IInstance with the door the engine would serve stood in."""

    # rocketlib gives IInstanceBase a read-only ``vector`` property; a class attribute
    # here shadows it, so a test can hand the instance its fake door.
    vector = None


def _instance(door: FakeVector, **settings: Any) -> _Instance:
    """An IInstance as the engine binds it: its IGlobal, its settings, its door.

    The table and the tool switches are the control's configuration: ``beginGlobal``
    holds them on the IGlobal, so they are set there; the rest are the call's settings.
    """
    inst = object.__new__(_Instance)
    inst.IGlobal = object.__new__(IGlobal)
    values = {**SETTINGS, **settings}
    inst.IGlobal.collection = values['collection'].strip()
    inst.IGlobal.expose_tools = values['expose_tools']
    inst.IGlobal.allow_write = values['allow_write']
    inst._settings = values
    inst.vector = door
    inst._objectIdsWritten = set()
    return inst


def _strip_comments(text: str) -> str:
    """services.json is JSON with whole-line // comments."""
    return '\n'.join(line for line in text.splitlines() if not line.strip().startswith('//'))


def _service() -> Dict[str, Any]:
    return json.loads(_strip_comments((_NODE_DIR / 'services.json').read_text(encoding='utf-8')))


def _resolve(conn_config):
    """Resolve a node config exactly as the engine does at start."""
    return resolveConfig(rocketlib.getServiceSchema('rocketride.rocketride_vector'), conn_config)


# ---- the Store: its settings -------------------------------------------------------


def test_the_store_reads_this_calls_settings_and_opens_nothing(door):
    store = Store(door, {**SETTINGS, 'collection': ' other ', 'score': 0.7, 'similarity': 'l2', 'hnsw_m': 40})

    assert (store.collection, store.threshold_search, store.metric) == ('other', 0.7, 'l2')
    # pgvector needs ef_construction >= 2 * m: 64 is raised to 80
    assert (store.hnsw_m, store.hnsw_ef_construction) == (40, 80)
    assert store.door is door
    assert door.calls == []


@pytest.mark.parametrize('collection', ['bad-name', '', '1abc', 'a' * 64])
def test_an_invalid_collection_is_refused_before_any_door_call(door, collection):
    with pytest.raises(ValueError, match='Invalid collection name'):
        Store(door, {**SETTINGS, 'collection': collection})
    assert door.calls == []


def test_an_unknown_metric_is_refused_naming_the_choices(door):
    with pytest.raises(ValueError, match=r"\['cosine', 'l2', 'inner_product'\]"):
        Store(door, {**SETTINGS, 'similarity': 'hamming'})


# ---- the Store: each primitive's door call ------------------------------------------


def test_the_first_write_ensures_the_collection_then_upserts_the_batch(door):
    store = Store(door, {**SETTINGS, 'similarity': 'inner_product', 'hnsw_m': 8, 'hnsw_ef_construction': 100})

    store.addChunks([_doc('a', [1.0, 0.0, 0.0]), _doc('a', [0.0, 1.0, 0.0], chunk_id=1)])

    assert door.names() == ['info', 'ensure', 'upsert']
    args, kwargs = door.last('ensure')
    assert args == ('docs',)
    assert kwargs == {
        'dims': 3,
        'metric': 'inner_product',
        'model': 'test-model',
        'index': {'m': 8, 'ef_construction': 100},
    }
    (collection, chunks), _ = door.last('upsert')
    assert collection == 'docs' and [chunk['chunkId'] for chunk in chunks] == [0, 1]
    assert (store.vectorSize, store.modelName) == (3, 'test-model')


def test_a_chunk_carries_exactly_the_doors_fields(door):
    # DocMetadata lets extra keys and the signature through; the table has no column for them
    store = Store(door, SETTINGS)
    doc = _doc('a', [1.0, 0.0], parent='/p', signature='sig', isTable=True, tableId=3, permissionId=7, extra='x')

    store.addChunks([doc])

    (_, chunks), _ = door.last('upsert')
    assert chunks == [
        {
            'objectId': 'a',
            'chunkId': 0,
            'content': 'document a chunk 0',
            'embedding': [1.0, 0.0],
            'parent': '/p',
            'nodeId': 'n1',
            'permissionId': 7,
            'isTable': True,
            'tableId': 3,
            'isDeleted': False,
        }
    ]
    assert tuple(chunks[0]) == CHUNK_FIELDS


def test_a_producers_own_model_name_and_vector_size_are_stored_as_given(door):
    """A document whose metadata holds modelName or vectorSize sends them, as the driver stored them.

    One without them sends neither, so the server's defaults (the embedding's width and '') stay. The values here
    match the collection (the embedding's width, the batch's model), as the server requires: it refuses a chunk
    whose size or model differs from the collection's.

    Fails before this change: both were dropped, and the server stored its defaults instead.
    """
    store = Store(door, SETTINGS)
    given = _doc('given', [1.0, 0.0], modelName='test-model', vectorSize=2)
    plain = _doc('plain', [0.0, 1.0])

    store.addChunks([given, plain])

    (_, chunks), _ = door.last('upsert')
    assert (chunks[0]['modelName'], chunks[0]['vectorSize']) == ('test-model', 2)
    assert tuple(chunks[1]) == CHUNK_FIELDS
    assert driver.OPTIONAL_CHUNK_FIELDS == ('vectorSize', 'modelName')


@pytest.mark.parametrize(
    'meta',
    [
        {'vectorSize': '5', 'modelName': 7},
        {'vectorSize': 5.0, 'modelName': b'm'},
        {'vectorSize': True, 'modelName': ['m']},
        {'vectorSize': -1, 'modelName': None},
        # A document read back from this store, where the row held nothing: the read path's defaults
        {'vectorSize': 0, 'modelName': ''},
    ],
    ids=['strings-and-int', 'float-and-bytes', 'bool-and-list', 'negative-and-none', 'read-back-defaults'],
)
def test_a_model_name_or_vector_size_of_another_type_or_empty_is_left_out(door, meta):
    """A vectorSize that is no whole number above 0, or a modelName that is no non-empty string, is not sent.

    The server then stores its defaults (the embedding's width and ''), so a producer whose metadata holds them as
    another type writes as it did when both were dropped, and a document read back with 0 and '' is written again
    with the width.

    Fails before this change: every value but None was sent, and the server refused the batch for the wrong type
    or stored 0 as the width.
    """
    store = Store(door, SETTINGS)

    store.addChunks([_doc('odd', [1.0, 0.0], **meta)])

    (_, chunks), _ = door.last('upsert')
    assert tuple(chunks[0]) == CHUNK_FIELDS


@pytest.mark.parametrize('check_collection', [True, False])
def test_a_document_under_the_setup_record_id_is_refused_before_any_write(door, check_collection):
    """A document whose objectId is the setup record's id is refused, and nothing reaches the door.

    That object holds the collection's model and width, which only ensure writes; a document under it would
    replace them.

    Fails before this change: the batch was ensured and upserted, the setup record replaced by the document.
    """
    store = Store(door, SETTINGS)
    batch = [_doc('a', [1.0, 0.0]), _doc(document_store.CONTROL_OBJECT_ID, [0.0, 1.0], vectorSize=5)]

    with pytest.raises(ValueError, match="objectId 'schema' is reserved for the collection's setup record"):
        store.addChunks(batch, checkCollection=check_collection)

    assert door.calls == [] and door.collections == {}


def test_a_numpy_embedding_reaches_the_door_as_it_is(door):
    # The door packs list[float] and numpy arrays alike; the node converts nothing
    store = Store(door, SETTINGS)
    embedding = np.array([0.6, 0.8], dtype=np.float32)

    store.addChunks([_doc('a', embedding)])

    (_, chunks), _ = door.last('upsert')
    assert chunks[0]['embedding'] is embedding
    question = QuestionText(text='q')
    question.embedding = embedding
    store.searchSemantic(question, DocFilter(limit=3))
    (_, query), _ = door.last('search')
    assert query is embedding


def test_a_write_to_an_existing_collection_checks_the_model_and_width_without_ensure(door):
    store = Store(door, SETTINGS)
    store.addChunks([_doc('a', [1.0, 0.0, 0.0])])
    door.calls.clear()

    with pytest.raises(Exception, match='uses test-model but the document was encoded with other'):
        store.addChunks([_doc('b', [1.0, 0.0, 0.0], model='other')])
    with pytest.raises(Exception, match='vector size of 3 but the document has 2'):
        store.addChunks([_doc('b', [1.0, 0.0])])

    assert door.names() == ['info', 'info']


def test_an_empty_batch_makes_no_door_call(door):
    # The door counterpart of store_postgres's test_empty_batch_does_not_create_a_collection
    Store(door, SETTINGS).addChunks([])

    assert door.calls == [] and door.collections == {}


def test_a_first_batch_that_disagrees_with_itself_creates_nothing(door):
    store = Store(door, SETTINGS)

    with pytest.raises(Exception, match='same vector size'):
        store.addChunks([_doc('a', [1.0, 0.0]), _doc('b', [1.0, 0.0, 0.0])])
    with pytest.raises(Exception, match='no embedding vectors'):
        store.addChunks([_doc('a', [])])

    assert 'ensure' not in door.names() and 'upsert' not in door.names()


def test_semantic_search_sends_the_embedding_the_filter_and_the_floor(door):
    store = Store(door, SETTINGS)
    store.addChunks([_doc('a', _unit(1, 0)), _doc('b', _unit(1, 1)), _doc('c', _unit(-1, 0.05))])
    question = QuestionText(text='q', embedding=_unit(1, 0), embedding_model='test-model')
    flt = DocFilter(limit=7, parent='/', isDeleted=None)

    docs = store.searchSemantic(question, flt)

    (collection, embedding), kwargs = door.last('search')
    assert collection == 'docs' and embedding == question.embedding
    assert kwargs == {
        'limit': 7,
        'filter': flt.model_dump(mode='json'),
        'min_score': MIN_SIMILARITY_SCORE,
        'ef_search': None,
        'metric': 'cosine',
        'exact_retry_below': 0.5,
        'with_embeddings': False,
    }
    # c scores below the 0.20 floor; a and b come back scored, best first
    assert [(doc.metadata.objectId, round(doc.score, 3)) for doc in docs] == [('a', 1.0), ('b', 0.707)]


@pytest.mark.parametrize(
    'similarity, score, retry_below',
    [('l2', 0.7, 0.7), ('inner_product', 0.1, MIN_SIMILARITY_SCORE), ('cosine', 'not a number', MIN_SIMILARITY_SCORE)],
)
def test_search_sends_the_calls_metric_and_retries_below_its_threshold(door, similarity, score, retry_below):
    # The call's metric ranks the search, whatever the collection was created with; the
    # results are cut at the fixed floor and the threshold decides only the exact retry,
    # max(0.20, threshold), as the psycopg2 driver's searchSemantic did
    Store(door, {**SETTINGS, 'similarity': 'cosine'}).addChunks([_doc('a', _unit(1, 0))])
    store = Store(door, {**SETTINGS, 'similarity': similarity, 'score': score})

    store.searchSemantic(QuestionText(text='q', embedding=_unit(1, 0)), DocFilter(limit=3))

    _, kwargs = door.last('search')
    assert kwargs['metric'] == similarity
    assert kwargs['exact_retry_below'] == retry_below
    assert kwargs['min_score'] == MIN_SIMILARITY_SCORE
    assert door.collections['docs']['metric'] == 'cosine'


def test_the_filter_is_the_whole_docfilter_none_values_kept(door):
    # limit=None is an unbounded (exact) search and isDeleted=None the active rows: a dropped key would not say so
    store = Store(door, SETTINGS)
    store.addChunks([_doc('a', _unit(1, 0))])

    store.searchSemantic(QuestionText(text='q', embedding=_unit(1, 0)), DocFilter(limit=None))

    _, kwargs = door.last('search')
    assert kwargs['limit'] is None
    assert kwargs['filter']['limit'] is None and 'isDeleted' in kwargs['filter']
    assert set(kwargs['filter']) == set(DocFilter.model_fields)


def test_semantic_search_without_an_embedding_says_so(door):
    store = Store(door, SETTINGS)
    store.addChunks([_doc('a', _unit(1, 0))])

    with pytest.raises(Exception, match='bind to an embedding module'):
        store.searchSemantic(QuestionText(text='q'), DocFilter())


def test_keyword_search_sends_the_question_text(door):
    store = Store(door, SETTINGS)
    store.addChunks([_doc('a', _unit(1, 0)), _doc('b', _unit(0, 1))])

    docs = store.searchKeyword(QuestionText(text='document b'), DocFilter(limit=5, nodeId='n1'))

    (collection, text), kwargs = door.last('keyword')
    assert (collection, text) == ('docs', 'document b')
    assert kwargs == {
        'limit': 5,
        'filter': DocFilter(limit=5, nodeId='n1').model_dump(mode='json'),
        'with_embeddings': False,
    }
    assert [(doc.metadata.objectId, doc.score) for doc in docs] == [('b', 0.0)]


def test_get_sends_the_filter_with_its_limit_and_offset(door):
    store = Store(door, SETTINGS)
    store.addChunks([_doc('a', _unit(1, 0)), _doc('a', _unit(0, 1), chunk_id=1), _doc('b', _unit(1, 1))])
    flt = DocFilter(objectIds=['a'], limit=1, offset=1)

    docs = store.get(flt)

    (collection,), kwargs = door.last('get')
    assert collection == 'docs' and kwargs == {
        'filter': flt.model_dump(mode='json'),
        'limit': 1,
        'offset': 1,
        'with_embeddings': False,
    }
    assert [(doc.metadata.objectId, doc.metadata.chunkId) for doc in docs] == [('a', 1)]


def test_a_returned_row_keeps_the_drivers_metadata_shape(door, monkeypatch):
    # A backend that returns the whole row (Postgres folds the column names) reads as the psycopg2 driver did.
    # The door answers the folded spelling only: a camelCase copy of a key would hide a rename the node missed
    store = Store(door, SETTINGS)
    folded = {
        'id': 9,
        'objectid': 'a',
        'chunkid': 0,
        'content': 'x',
        'parent': None,
        'nodeid': None,
        'permissionid': None,
        'isdeleted': False,
        'istable': None,
        'tableid': None,
        'modelname': 'm',
        'vectorsize': 2,
    }

    def get(collection, **kwargs):
        door._log('get', collection, **kwargs)
        return [dict(folded)]

    monkeypatch.setattr(door, 'get', get)

    (doc,) = store.get(DocFilter(objectIds=['a']))

    meta = doc.metadata.model_dump()
    assert (meta['objectId'], meta['chunkId'], meta['id'], meta['isDeleted']) == ('a', 0, 9, False)
    assert (meta['parent'], meta['nodeId'], meta['permissionId'], meta['isTable'], meta['tableId']) == (
        '',
        '',
        0,
        False,
        0,
    )
    assert (meta['modelName'], meta['vectorSize']) == ('m', 2)
    assert doc.embedding is None and doc.page_content == 'x'


def test_a_missing_collection_reads_as_it_did_with_no_info_before_a_read(door):
    """Every read, delete and mark of an absent collection answers what the info check returned early.

    The node returned [], {}, 0 or nothing after info said the collection was absent; the server's
    operations answer an absent collection empty (vector.py _search, _keyword, _get, _list, _paths,
    _render, _delete, _set_deleted), so the same answers come with no info call. Only the row count
    and a semantic search without an embedding (which has nothing to send) still ask info.

    Fails before this change: every primitive called info first.
    """
    store = Store(door, SETTINGS)

    assert store.searchSemantic(QuestionText(text='q', embedding=[1.0]), DocFilter()) == []
    assert store.searchKeyword(QuestionText(text='q'), DocFilter()) == []
    assert store.get(DocFilter()) == []
    assert store.get(DocFilter(), checkCollection=False) == []
    assert store.listDocuments() == []
    assert store.countDocuments() == 0
    assert store.getPaths() == {}
    assert store.markDeleted(['a']) == 0 and store.markActive(['a']) == 0
    assert store.remove(['a']) is None
    rendered: List[str] = []
    store.render('a', rendered.append)

    assert rendered == []
    assert 'info' not in door.names()
    assert door.names() == [
        'search',
        'keyword',
        'get',
        'get',
        'list',
        'list',
        'paths',
        'set_deleted',
        'set_deleted',
        'delete',
        'render',
    ]
    assert door.collections == {}

    # The two that still ask: the row count, and a search with no embedding to send ([] as before)
    door.calls.clear()
    assert store.count_documents() == 0
    assert store.searchSemantic(QuestionText(text='q'), DocFilter()) == []
    assert door.names() == ['info', 'info']


def test_the_collection_check_reads_model_and_width_from_info(door):
    store = Store(door, SETTINGS)
    assert store.doesCollectionExist() is False

    door.collections['docs'] = {'dims': 4, 'metric': 'cosine', 'model': 'm', 'index': None, 'rows': []}
    assert store.doesCollectionExist() is True
    assert (store.vectorSize, store.modelName) == (4, 'm')
    assert door.names() == ['info', 'info']


def test_a_server_without_setup_rows_reports_a_missing_record_as_no_dims(door, monkeypatch):
    # A backend that predates setupRows: no dims is no setup record
    store = Store(door, SETTINGS)
    monkeypatch.setattr(door, 'info', lambda collection, **_: {'exists': True, 'dims': 0, 'model': ''})

    with pytest.raises(Exception, match=r'setup record is missing or invalid \(found 0, expected 1\)'):
        store.doesCollectionExist()


def test_remove_and_the_trash_marks_call_the_door(door):
    store = Store(door, SETTINGS)
    store.addChunks([_doc('a', _unit(1, 0)), _doc('a', _unit(0, 1), chunk_id=1), _doc('b', _unit(1, 1))])

    assert store.markDeleted(['a']) == 2
    assert door.last('set_deleted') == (('docs', ['a'], True), {})
    assert store.markActive(['a', 'zz']) == 2
    assert door.last('set_deleted') == (('docs', ['a', 'zz'], False), {})
    store.remove(['b'])
    assert door.last('delete') == (('docs', ['b']), {})


def test_a_mark_whose_count_the_door_does_not_report_is_none(door, monkeypatch):
    store = Store(door, SETTINGS)
    store.addChunks([_doc('a', _unit(1, 0))])
    monkeypatch.setattr(door, 'set_deleted', lambda *args: {})

    assert store.markDeleted(['a']) is None


def test_the_listing_maps_the_doors_items_and_total(door):
    store = Store(door, SETTINGS)
    store.addChunks(
        [_doc('a', _unit(1, 0), parent='/x'), _doc('a', _unit(0, 1), chunk_id=1, parent='/x'), _doc('b', _unit(1, 1))]
    )

    rows = store.listDocuments(parent=None, offset=0, limit=10, deleted=False)

    assert door.last('list') == (('docs',), {'parent': None, 'deleted': False, 'offset': 0, 'limit': 10})
    assert rows == [
        {'object_id': 'a', 'parent': '/x', 'chunk_count': 2},
        {'object_id': 'b', 'parent': '/', 'chunk_count': 1},
    ]
    assert store.countDocuments(parent='/x', deleted=False) == 1
    assert door.last('list') == (('docs',), {'parent': '/x', 'deleted': False, 'offset': 0, 'limit': 1})


def test_the_listing_tool_pages_by_cursor_and_prefix_over_the_door(door):
    inst = _instance(door)
    Store(door, SETTINGS).addChunks(
        [_doc(name, _unit(1, 0), parent=parent) for name, parent in (('a', '/x/1'), ('b', '/x/2'), ('c', '/y'))]
    )

    page = inst.list_documents({'after': 'a', 'path_prefix': '/x', 'limit': 1})

    assert [row['object_id'] for row in page['documents']] == ['b']
    assert (page['total'], page['has_more']) == (2, False)
    read, counted = [kwargs for op, _, kwargs in door.calls if op == 'list'][-2:]
    assert (read['after'], read['path_prefix']) == ('a', '/x')
    assert counted['path_prefix'] == '/x' and 'after' not in counted


def test_paths_and_render_call_the_door(door):
    store = Store(door, SETTINGS)
    store.addChunks([_doc('a', _unit(1, 0), parent='/x'), _doc('a', _unit(0, 1), chunk_id=1, parent='/x')])

    assert store.getPaths(parent='/x', offset=0, limit=5) == {'/x': 'a'}
    assert door.last('paths') == (('docs',), {'parent': '/x', 'offset': 0, 'limit': 5})
    rendered: List[str] = []
    store.render('a', rendered.append)
    assert door.last('render') == (('docs', 'a'), {})
    assert rendered == ['document a chunk 0document a chunk 1']


def test_count_documents_is_the_doors_row_count(door):
    store = Store(door, SETTINGS)
    store.addChunks([_doc('a', _unit(1, 0)), _doc('b', _unit(0, 1))])

    # Two documents and the control row, as the table counts them
    assert store.count_documents() == 3


def test_a_wide_collection_warns_that_it_has_no_index(door, warnings):
    store = Store(door, SETTINGS)
    wide = [0.0] * 2001
    wide[0] = 1.0

    store.addChunks([_doc('a', wide)])

    assert len(warnings) == 1 and 'at most 2000 dimensions; got 2001' in warnings[0]
    store.addChunks([_doc('b', wide)])  # the collection exists: nothing more to say
    assert len(warnings) == 1


def test_a_door_refusal_reaches_the_caller_unchanged(door, monkeypatch):
    class DoorRefused(RuntimeError):
        pass

    def refuse(*args, **kwargs):
        raise DoorRefused('you are not a member of Development')

    store = Store(door, SETTINGS)
    store.addChunks([_doc('a', _unit(1, 0))])
    monkeypatch.setattr(door, 'search', refuse)

    with pytest.raises(DoorRefused, match='not a member'):
        store.searchSemantic(QuestionText(text='q', embedding=_unit(1, 0)), DocFilter())


# ---- the Store: large batches --------------------------------------------------------


def _upserts(door: FakeVector) -> List[List[Dict[str, Any]]]:
    """The chunks of each upsert the door was sent, in order."""
    return [args[1] for op, args, _ in door.calls if op == 'upsert']


def _ids(chunks) -> List[tuple]:
    """(objectId, chunkId) of each chunk dict, in order."""
    return [(chunk['objectId'], chunk['chunkId']) for chunk in chunks]


def test_a_batch_over_the_doors_chunk_bound_is_written_in_slices(door):
    # The driver wrote any batch in one transaction; one upsert takes at most 25,000 chunks.
    # The one object spans both slices: its chunk 0 is in the first, which replaces it, and
    # the second only adds, so every chunk is kept
    store = Store(door, SETTINGS)
    batch = [_doc('big', [1.0, 0.0], chunk_id=chunk_id) for chunk_id in range(25_001)]

    store.addChunks(batch)

    assert [len(part) for part in _upserts(door)] == [25_000, 1]
    assert sorted(row['chunkId'] for row in door._rows('docs')) == list(range(25_001))


def test_a_batch_over_the_request_limit_is_written_in_slices_under_it(door, warnings):
    # About 18 KB a chunk on the wire (3072 dims as base64 float32, and its text): 4,000
    # chunks are 70 MiB, several times what one door request holds (MAX_REQUEST_BYTES). Each
    # slice stays under the node's target, three quarters of that limit, the batch order is
    # kept, and the objects split between slices keep every chunk
    embedding = np.zeros(3072, dtype=np.float32)
    embedding[0] = 1.0
    batch = []
    for index in range(4_000):
        doc = _doc(f'obj-{index // 100}', embedding, chunk_id=index % 100)
        doc.page_content = 'x' * 1_600
        batch.append(doc)
    assert FakeVector.wire_bytes([Store._chunk(doc) for doc in batch]) > FakeVector.max_bytes

    Store(door, SETTINGS).addChunks(batch)

    parts = _upserts(door)
    assert len(parts) >= 2
    assert all(FakeVector.wire_bytes(part) <= driver.UPSERT_TARGET_BYTES for part in parts)
    assert [ids for part in parts for ids in _ids(part)] == [(d.metadata.objectId, d.metadata.chunkId) for d in batch]
    assert len(door._rows('docs')) == 4_000


def test_the_slice_target_follows_the_doors_request_limit():
    # The node packed slices of 48 MiB while the door refused a request over 1 MiB, so every
    # batch between the two was refused whole. The target is derived from the server's limit
    assert driver.UPSERT_TARGET_BYTES == driver.MAX_REQUEST_BYTES * 3 // 4
    assert driver.MAX_REQUEST_BYTES is MAX_REQUEST_BYTES


def test_a_batch_just_over_the_request_limit_is_two_upserts_each_within_it(door):
    # 1,100 chunks of 3072 dims with 1,600 characters are about 19 MiB: over one request,
    # under the 48 MiB the node used to send as one upsert. Every upsert is one the door takes
    embedding = np.zeros(3072, dtype=np.float32)
    embedding[0] = 1.0
    batch = []
    for index in range(1_100):
        doc = _doc('book', embedding, chunk_id=index)
        doc.page_content = 'x' * 1_600
        batch.append(doc)
    assert MAX_REQUEST_BYTES < FakeVector.wire_bytes([Store._chunk(doc) for doc in batch]) < 48 * 1024 * 1024

    Store(door, SETTINGS).addChunks(batch)

    parts = _upserts(door)
    assert len(parts) == 2
    assert all(FakeVector.wire_bytes(part) <= MAX_REQUEST_BYTES for part in parts)
    assert door.names().count('begin') == 1 and door.names().count('commit') == 1
    assert sorted(row['chunkId'] for row in door._rows('docs')) == list(range(1_100))


def test_an_object_whose_chunk_0_comes_late_keeps_every_chunk_across_slices(door, monkeypatch):
    # In one upsert the server replaces object a once, then inserts all of it. Sliced as
    # sent, [a1, a2] then [a0, b0], the second slice's replace would delete a1 and a2, so
    # a's chunk 0 is moved ahead of its other chunks first
    monkeypatch.setattr(driver, 'UPSERT_MAX_CHUNKS', 2)
    door.max_chunks = 2
    store = Store(door, SETTINGS)
    vec = _unit(1, 0)

    store.addChunks([_doc('a', vec, chunk_id=1), _doc('a', vec, chunk_id=2), _doc('a', vec), _doc('b', vec)])

    assert [_ids(part) for part in _upserts(door)] == [[('a', 0), ('a', 1)], [('a', 2), ('b', 0)]]
    assert sorted(_ids(door._rows('docs'))) == [('a', 0), ('a', 1), ('a', 2), ('b', 0)]


@pytest.mark.parametrize(
    'batch_ids',
    [
        # As sent, a's second chunk 0 falls in a later slice than its first
        [('a', 0), ('a', 1), ('b', 0), ('a', 0), ('a', 2)],
        # As sent, a's two chunk 0s straddle a slice boundary
        [('b', 0), ('a', 0), ('a', 1), ('a', 0)],
    ],
)
def test_a_repeated_chunk_0_across_slices_keeps_the_rows_the_unsliced_upsert_keeps(door, monkeypatch, batch_ids):
    """A sliced batch replaces an object once, as the unsliced upsert does.

    Unsliced, the server deletes each object whose chunk 0 the batch holds once (one DELETE of the
    distinct objectIds), then inserts every row, both chunk 0s included (vector.py _upsert and
    _object_ids_to_replace). Sliced, the slice holding the second chunk 0 replaced the object again
    and deleted what the earlier slice of the same batch wrote.

    Fails before this change: the later slice's replace dropped a's earlier rows of the batch.
    """

    def batch() -> List[Doc]:
        docs = []
        for n, (object_id, chunk_id) in enumerate(batch_ids):
            doc = _doc(object_id, _unit(1, n + 1), chunk_id=chunk_id)
            doc.page_content = f'{object_id}/{chunk_id} #{n}'
            docs.append(doc)
        return docs

    def seed(fake: FakeVector) -> None:
        # a is stored before the batch: the batch's chunk 0 replaces both of these rows
        old = [_doc('a', _unit(1, 0), chunk_id=chunk_id) for chunk_id in (0, 7)]
        for doc in old:
            doc.page_content = f'old a/{doc.metadata.chunkId}'
        Store(fake, SETTINGS).addChunks(old)

    def stored(fake: FakeVector) -> List[tuple]:
        return sorted((row['objectId'], row['chunkId'], row['content']) for row in fake._rows('docs'))

    # The unsliced upsert: one upsert for the batch, the old a gone, every row of the batch kept
    unsliced = FakeVector()
    seed(unsliced)
    Store(unsliced, SETTINGS).addChunks(batch())
    assert len(_upserts(unsliced)) == 2 and 'begin' not in unsliced.names()
    assert len(stored(unsliced)) == len(batch_ids)
    assert not any(content.startswith('old') for _, _, content in stored(unsliced))

    # The same batch sliced two chunks at a time
    seed(door)
    monkeypatch.setattr(driver, 'UPSERT_MAX_CHUNKS', 2)
    door.max_chunks = 2
    Store(door, SETTINGS).addChunks(batch())

    parts = _upserts(door)[1:]
    assert len(parts) >= 2 and 'begin' in door.names() and not door.in_transaction
    assert stored(door) == stored(unsliced)
    # One slice replaces a, and it holds both of a's chunk 0s
    assert [_ids(part).count(('a', 0)) for part in parts if ('a', 0) in _ids(part)] == [2]


def test_a_batch_within_the_bounds_is_one_upsert_in_its_own_order(door):
    # Nothing is reordered when no slicing is needed: the server's one unit, as before, and no
    # transaction is opened, so it takes no open-transaction slot
    store = Store(door, SETTINGS)
    vec = _unit(1, 0)

    store.addChunks([_doc('a', vec, chunk_id=1), _doc('a', vec)])

    assert [_ids(part) for part in _upserts(door)] == [[('a', 1), ('a', 0)]]
    assert 'begin' not in door.names()


def test_a_sliced_batch_is_written_in_one_transaction(door, monkeypatch):
    """A sliced batch is whole, as the driver's one transaction was: begin, every slice, commit.

    Fails before this change: the slices were each their own unit, with no begin or commit.
    """
    monkeypatch.setattr(driver, 'UPSERT_MAX_CHUNKS', 2)
    door.max_chunks = 2
    vec = _unit(1, 0)

    Store(door, SETTINGS).addChunks([_doc('a', vec), _doc('a', vec, chunk_id=1), _doc('b', vec)])

    written = [name for name in door.names() if name in ('begin', 'upsert', 'commit', 'rollback')]
    assert written == ['begin', 'upsert', 'upsert', 'commit']
    assert not door.in_transaction
    assert sorted(_ids(door._rows('docs'))) == [('a', 0), ('a', 1), ('b', 0)]


def test_every_upsert_names_the_batchs_model_so_the_server_checks_it(door, monkeypatch):
    """Each upsert of a checked batch names the documents' embedding model, one upsert or every slice.

    Fails before this change: the upserts named no model, so a collection that came to hold
    another model after the node read it took the batch.
    """
    store = Store(door, SETTINGS)
    vec = _unit(1, 0)

    # One upsert
    store.addChunks([_doc('a', vec)])
    assert door.last('upsert')[1] == {'model': 'test-model'}

    # Every slice of a sliced batch
    monkeypatch.setattr(driver, 'UPSERT_MAX_CHUNKS', 2)
    door.max_chunks = 2
    door.calls.clear()
    store.addChunks([_doc('a', vec), _doc('a', vec, chunk_id=1), _doc('b', vec)])
    upserts = [kwargs for op, _, kwargs in door.calls if op == 'upsert']
    assert upserts == [{'model': 'test-model'}, {'model': 'test-model'}]

    # The collection read as the batch's model but holding another by the write: refused, nothing written
    real_info = door.info

    def info_before_the_change(collection, **kwargs):
        answer = real_info(collection, **kwargs)
        door.collections[collection]['model'] = 'other'
        return answer

    monkeypatch.setattr(door, 'info', info_before_the_change)
    before = _ids(door._rows('docs'))
    with pytest.raises(RuntimeError, match='uses other but the document was encoded with test-model'):
        store.addChunks([_doc('c', vec)])
    assert _ids(door._rows('docs')) == before


def test_a_slice_that_fails_writes_none_of_the_batch(door, monkeypatch):
    """A later slice refused rolls back the earlier ones: the stored documents are as they were.

    Fails before this change: the first slice stayed written when the second failed.
    """
    store = Store(door, SETTINGS)
    store.addChunks([_doc('kept', _unit(1, 0))])
    monkeypatch.setattr(driver, 'UPSERT_MAX_CHUNKS', 2)
    door.max_chunks = 2
    vec = _unit(1, 0)
    first = True
    real_upsert = door.upsert

    def second_slice_refused(collection, chunks, **kwargs):
        nonlocal first
        if not first:
            raise RuntimeError('the second slice is refused')
        first = False
        return real_upsert(collection, chunks, **kwargs)

    door.upsert = second_slice_refused

    with pytest.raises(RuntimeError, match='second slice'):
        store.addChunks([_doc('a', vec), _doc('a', vec, chunk_id=1), _doc('b', vec)])

    assert 'rollback' in door.names() and not door.in_transaction
    assert _ids(door._rows('docs')) == [('kept', 0)]


@pytest.mark.parametrize('rollback_ends_it', [True, False])
def test_a_rollback_that_fails_keeps_the_slice_error(door, monkeypatch, warnings, rollback_ends_it):
    """The error that stopped a sliced write reaches the caller even when the rollback fails too.

    The rollback's failure is named in a warning; a transaction the door still holds open after it
    is let go by closing the door's handle (the server rolls it back on close).

    Fails before this change: the rollback's error replaced the slice's.
    """
    store = Store(door, SETTINGS)
    store.addChunks([_doc('kept', _unit(1, 0))])
    monkeypatch.setattr(driver, 'UPSERT_MAX_CHUNKS', 2)
    door.max_chunks = 2
    vec = _unit(1, 0)
    first = True
    real_upsert = door.upsert

    def second_slice_refused(collection, chunks, **kwargs):
        nonlocal first
        if not first:
            raise RuntimeError('the second slice is refused')
        first = False
        return real_upsert(collection, chunks, **kwargs)

    def rollback_lost():
        door._log('rollback')
        if rollback_ends_it:
            door._snapshot = None
        raise RuntimeError('rollback: no answer came')

    door.upsert = second_slice_refused
    door.rollback = rollback_lost

    with pytest.raises(RuntimeError, match='second slice'):
        store.addChunks([_doc('a', vec), _doc('a', vec, chunk_id=1), _doc('b', vec)])

    assert 'rollback' in door.names()
    assert any('Rolling back the vector write failed' in text and 'no answer came' in text for text in warnings)
    assert ('close' in door.names()) is not rollback_ends_it


def test_a_single_chunk_over_the_request_limit_fails_with_the_doors_error(door):
    store = Store(door, SETTINGS)
    store.addChunks([_doc('a', _unit(1, 0))])
    door.max_bytes = 1_000
    big = _doc('b', _unit(0, 1))
    big.page_content = 'x' * 2_000

    with pytest.raises(RequestTooLarge):
        store.addChunks([big])

    assert _ids(door._rows('docs')) == [('a', 0)]


# ---- the Store: a document's own isDeleted --------------------------------------------


def test_a_documents_isdeleted_is_stored_as_its_metadata_gives_it(door):
    # The driver wrote metadata.isDeleted as given: True is trashed; None, whether the
    # metadata says null or has no isDeleted at all (DocMetadata's default), is NULL. Neither
    # is active to any read; only True is in the trash listing
    store = Store(door, SETTINGS)
    trashed = _doc('trashed', _unit(1, 0), isDeleted=True)
    null = _doc('null', _unit(1, 0.1))
    null.metadata.isDeleted = None
    absent = Doc(
        page_content='document absent chunk 0',
        metadata=DocMetadata(objectId='absent', chunkId=0, nodeId='n1', parent='/'),
    )
    absent.embedding = _unit(1, 0.2)
    absent.embedding_model = 'test-model'
    live = _doc('live', _unit(1, 0.3))

    store.addChunks([trashed, null, absent, live])

    (_, chunks), _ = door.last('upsert')
    assert [(chunk['objectId'], chunk['isDeleted']) for chunk in chunks] == [
        ('trashed', True),
        ('null', None),
        ('absent', None),
        ('live', False),
    ]
    question = QuestionText(text='document', embedding=_unit(1, 0))
    assert [doc.metadata.objectId for doc in store.searchSemantic(question, DocFilter(limit=10))] == ['live']
    assert [doc.metadata.objectId for doc in store.searchKeyword(question, DocFilter(limit=10))] == ['live']
    assert [doc.metadata.objectId for doc in store.get(DocFilter())] == ['live']
    assert store.getPaths() == {'/': 'live'}
    assert [row['object_id'] for row in store.listDocuments()] == ['live']
    assert [row['object_id'] for row in store.listDocuments(deleted=True)] == ['trashed']
    # A filter asking for deleted rows reads every state, as the driver's did
    assert sorted(doc.metadata.objectId for doc in store.get(DocFilter(isDeleted=True))) == [
        'absent',
        'live',
        'null',
        'trashed',
    ]


# ---- the Store: the existence check and the setup records ---------------------------------


def _stored(door: FakeVector, setup_rows: int, *objects: str) -> None:
    """Give the backend a 2-dim collection 'docs': this many setup records, one live chunk per object."""
    door.collections['docs'] = {
        'dims': 2,
        'metric': 'cosine',
        'model': 'test-model',
        'index': None,
        'setupRows': setup_rows,
        'rows': [
            {
                'objectId': name,
                'chunkId': 0,
                'content': f'document {name} chunk 0',
                'embedding': _unit(1, 0) if index == 0 else _unit(0, 1),
                'parent': f'/{name}',
                'nodeId': 'n1',
                'permissionId': 0,
                'isTable': False,
                'tableId': 0,
                'isDeleted': False,
            }
            for index, name in enumerate(objects)
        ],
    }


def test_only_the_row_count_asks_the_door_to_count(door):
    # Only count_documents runs COUNT(*); of the rest only the write asks info at all
    store = Store(door, SETTINGS)
    store.addChunks([_doc('a', _unit(1, 0))])
    store.searchSemantic(QuestionText(text='q', embedding=_unit(1, 0)), DocFilter(limit=3))
    store.get(DocFilter())
    store.listDocuments()
    store.render('a', lambda text: None)

    assert [kwargs for op, _, kwargs in door.calls if op == 'info'] == [{'count': False}]
    door.calls.clear()
    assert store.count_documents() == 2
    assert door.calls == [('info', ('docs',), {'count': True})]


def test_a_read_on_a_collection_asks_no_info_and_a_write_still_does(door):
    """Info reads the setup record, a scan of the table, so no read asks it first.

    Every search, keyword, get, listing, paths and render, and every delete and trash mark, goes
    straight to its own operation; the write (createCollection), the stats tool's model read
    (doesCollectionExist) and the row count still ask info.

    Fails before this change: each of those reads, deletes and marks called info first.
    """
    store = Store(door, SETTINGS)
    store.addChunks([_doc('a', _unit(1, 0)), _doc('a', _unit(0, 1), chunk_id=1), _doc('b', _unit(1, 1))])
    door.calls.clear()
    question = QuestionText(text='document', embedding=_unit(1, 0))

    assert [doc.metadata.objectId for doc in store.searchSemantic(question, DocFilter())] == ['a', 'b']
    assert len(store.searchKeyword(question, DocFilter())) == 3
    assert len(store.get(DocFilter())) == 3
    assert [row['object_id'] for row in store.listDocuments()] == ['a', 'b'] and store.countDocuments() == 2
    assert store.getPaths() == {'/': 'a'}
    rendered: List[str] = []
    store.render('a', rendered.append)
    assert rendered == ['document a chunk 0document a chunk 1']
    assert store.markDeleted(['b']) == 1 and store.markActive(['b']) == 1
    store.remove(['b'])

    assert 'info' not in door.names()

    # The write still reads the collection's model and width first
    door.calls.clear()
    store.addChunks([_doc('c', _unit(1, 0))])
    assert door.names() == ['info', 'upsert']

    # So do the stats tool's model read and the row count
    door.calls.clear()
    assert store.doesCollectionExist() is True
    assert store.count_documents() == 4
    assert door.calls == [('info', ('docs',), {'count': False}), ('info', ('docs',), {'count': True})]


def test_the_setup_records_warning_comes_only_where_info_still_runs(door, warnings):
    """Two setup records are named by the row count, once, and never by a read, delete or mark.

    Fails before this change: the first read's info warned.
    """
    _stored(door, 2, 'a', 'b')
    store = Store(door, SETTINGS)

    store.searchSemantic(QuestionText(text='q', embedding=_unit(1, 0)), DocFilter())
    store.get(DocFilter())
    store.markDeleted(['a'])
    store.remove(['b'])
    assert warnings == []

    store.count_documents()
    store.count_documents()
    assert len(warnings) == 1 and "'docs' has 2 setup records" in warnings[0]


def test_no_read_asks_the_door_for_embeddings(door):
    # A returned Doc never carries its embedding, as the driver's did not; the reply's cap is
    # left to the rows
    store = Store(door, SETTINGS)
    store.addChunks([_doc('a', _unit(1, 0))])
    question = QuestionText(text='document', embedding=_unit(1, 0))

    docs = (
        store.searchSemantic(question, DocFilter())
        + store.searchKeyword(question, DocFilter())
        + store.get(DocFilter())
    )

    assert len(docs) == 3 and all(doc.embedding is None for doc in docs)
    assert all(kwargs['with_embeddings'] is False for op, _, kwargs in door.calls if op in ('search', 'keyword', 'get'))


@pytest.mark.parametrize('setup_rows', [0, 2])
def test_a_collection_without_exactly_one_setup_record_still_reads_and_deletes(door, warnings, setup_rows):
    # The driver checked only that the table existed, so every read, delete and trash mark
    # went on; only a write read the setup record. Several records are named once per Store
    _stored(door, setup_rows, 'a', 'b')
    store = Store(door, SETTINGS)

    assert [
        doc.metadata.objectId
        for doc in store.searchSemantic(QuestionText(text='q', embedding=_unit(1, 0)), DocFilter())
    ] == ['a']
    assert [doc.metadata.objectId for doc in store.searchKeyword(QuestionText(text='document b'), DocFilter())] == ['b']
    assert [doc.metadata.objectId for doc in store.get(DocFilter())] == ['a', 'b']
    assert [row['object_id'] for row in store.listDocuments()] == ['a', 'b'] and store.countDocuments() == 2
    assert store.getPaths() == {'/a': 'a', '/b': 'b'}
    rendered: List[str] = []
    store.render('a', rendered.append)
    assert rendered == ['document a chunk 0']
    assert store.markDeleted(['a']) == 1 and store.markActive(['a']) == 1
    store.remove(['b'])
    assert [doc.metadata.objectId for doc in store.get(DocFilter())] == ['a']
    assert store.count_documents() == 1 + setup_rows

    if setup_rows > 1:
        assert len(warnings) == 1 and "'docs' has 2 setup records" in warnings[0]
    else:
        assert warnings == []


@pytest.mark.parametrize('setup_rows', [0, 2])
def test_a_write_to_a_collection_without_exactly_one_setup_record_is_refused(door, warnings, setup_rows):
    _stored(door, setup_rows, 'a')
    store = Store(door, SETTINGS)

    with pytest.raises(
        Exception,
        match=rf'Error checking collection: Collection setup record is missing or invalid '
        rf'\(found {setup_rows}, expected 1\)',
    ):
        store.addChunks([_doc('c', _unit(1, 1))])

    assert 'upsert' not in door.names() and 'ensure' not in door.names()


# ---- the instance: one Store on its own door --------------------------------------


def test_the_instance_builds_one_store_on_its_door_for_the_config_scope(door):
    inst = _instance(door, scope='@Development', collection='mine', similarity='l2')

    store = inst._store()

    assert isinstance(store, Store) and store.door is door
    assert door.scopes == ['@Development']
    assert (store.collection, store.metric) == ('mine', 'l2')
    assert inst._store() is store and door.scopes == ['@Development']


@pytest.mark.parametrize('scope', ['@team', '@org', '@me'])
def test_every_scope_word_is_handed_to_the_door_as_written(door, scope):
    _instance(door, scope=scope)._store()
    assert door.scopes == [scope]


def test_an_empty_scope_reaches_the_orgs_database_never_the_callers_own(door):
    """An empty scope is read as @org, as the setting says: the door gets '@org', not the empty word (the caller's own)."""
    _instance(door, scope='')._store()
    assert door.scopes == ['@org']


def test_two_instances_of_one_iglobal_build_their_own_stores(door):
    # One IGlobal serves every caller; each binding's instance has its own door and Store
    first, second = _instance(door), _instance(FakeVector())
    second.IGlobal = first.IGlobal

    assert first._store() is not second._store()
    assert first._store().door is door and second._store().door is not door


def test_the_instance_needs_no_store_cache_on_the_iglobal(door):
    inst = _instance(door)

    inst._require_store_open()
    assert not hasattr(inst.IGlobal, '_stores')


def test_render_object_reads_the_instances_store(door):
    inst = _instance(door)
    inst._store().addChunks([_doc('a', _unit(1, 0))])
    sent: List[str] = []
    inst.instance = SimpleNamespace(sendText=sent.append)
    obj = SimpleNamespace(hasVectorBatchId=True, vectorBatchId=1, objectId='a')

    with pytest.raises(Exception):  # preventDefault: the node rendered it
        inst.renderObject(obj)

    assert sent == ['document a chunk 0']


# ---- the lanes and the tools end to end over the door ------------------------------


def test_the_documents_lane_writes_through_the_door(door):
    inst = _instance(door)

    inst.writeDocuments([_doc('a', _unit(1, 0)), _doc('a', _unit(0, 1), chunk_id=1)])

    assert door.names() == ['info', 'ensure', 'upsert']
    assert [row['chunkId'] for row in door._rows('docs')] == [0, 1]


def test_the_questions_lane_answers_from_the_door(door):
    inst = _instance(door)
    inst.writeDocuments([_doc('a', _unit(1, 0)), _doc('b', _unit(0, 1))])
    answers: list = []
    inst.instance = SimpleNamespace(getListeners=lambda: ['answers'], writeAnswers=answers.append)
    question = Question(
        type=QuestionType.SEMANTIC,
        questions=[QuestionText(text='q', embedding=_unit(1, 0.1), embedding_model='test-model')],
    )

    with pytest.raises(Exception):  # preventDefault: the lane was handled
        inst.writeQuestions(question)

    # b scores below the 0.5 threshold of the lane; a above it
    (answer,) = answers
    assert [doc['metadata']['objectId'] for doc in json.loads(answer.getText())] == ['a']


def test_hybrid_search_makes_the_table_with_keywords_and_answers_in_the_doors_merged_order(door):
    inst = _instance(door, hybrid=True, score=0.6)
    inst.writeDocuments([_doc('a', _unit(1, 0)), _doc('b', _unit(0, 1))])
    answers: list = []
    inst.instance = SimpleNamespace(getListeners=lambda: ['answers'], writeAnswers=answers.append)
    question = Question(
        type=QuestionType.SEMANTIC,
        filter=DocFilter(parents=['@org', '/']),
        questions=[QuestionText(text='invoice totals', embedding=_unit(1, 0.1), embedding_model='test-model')],
    )

    with pytest.raises(Exception):  # preventDefault: the lane was handled
        inst.writeQuestions(question)

    assert door.last('ensure')[1]['keywords'] is True
    (collection, text, _), sent = door.last('hybrid')
    # The lane's threshold is the meaning list's floor, sent to the server with the question's own filter
    assert (collection, text, sent['min_score'], sent['filter']['parents']) == (
        'docs',
        'invoice totals',
        0.6,
        ['@org', '/'],
    )
    # Merged scores order the list and sit far below the threshold, which the server already applied
    (answer,) = answers
    assert [doc['metadata']['objectId'] for doc in json.loads(answer.getText())] == ['b', 'a']
    # Each hit keeps its rank in both lists, for the retrieval scores (p08-local), and its similarity score
    # in the meaning list, for MCP search's relevance floor
    assert [
        (doc['metadata']['keywordRank'], doc['metadata'].get('meaningRank'), doc['metadata'].get('meaningScore'))
        for doc in json.loads(answer.getText())
    ] == [
        (1, 1, 0.75),
        (2, None, None),
    ]


def test_hybrid_search_sends_no_ranking_by_default_and_the_pipelines_ranking_when_it_names_one(door):
    question = Question(
        type=QuestionType.SEMANTIC,
        questions=[QuestionText(text='invoice totals', embedding=_unit(1, 0.1), embedding_model='test-model')],
    )

    def ask(**settings):
        inst = _instance(door, hybrid=True, **settings)
        inst.writeDocuments([_doc('a', _unit(1, 0))])
        inst.instance = SimpleNamespace(getListeners=lambda: ['answers'], writeAnswers=lambda _: None)
        with pytest.raises(Exception):  # preventDefault: the lane was handled
            inst.writeQuestions(question)
        return door.last('hybrid')[1]

    # A pipeline that names no ranking, or the standard one, makes the call it made before the setting existed
    assert 'ranking' not in ask()
    assert 'ranking' not in ask(hybrid_ranking='standard')
    assert ask(hybrid_ranking='catalog')['ranking'] == 'catalog'
    # The schema: standard by default, the two rankings the door knows, hidden from the config panel, never a call's
    assert _resolve({})['hybrid_ranking'] == 'standard'
    assert _resolve({'hybrid': True, 'hybrid_ranking': 'catalog'})['hybrid_ranking'] == 'catalog'
    with pytest.raises(ConfigError, match='hybrid_ranking'):
        _resolve({'hybrid_ranking': 'bm25'})
    definition = _service()['propertyDefinitions']['rrvector.hybrid_ranking']
    assert definition['hidden'] is True and 'param' not in definition
    assert [value for value, _ in definition['enum']] == ['standard', 'catalog']


def test_the_tools_round_trip_over_the_door(door):
    inst = _instance(door, scope='@team')
    vectors = {name: _unit(*values) for name, values in (('a', (1, 0, 0)), ('b', (0, 1, 0)), ('c', (0, 0, 1)))}
    documents = [
        {
            'content': f'document {name}',
            'object_id': f'obj-{name}',
            'metadata': {'parent': f'/{name}'},
            'embedding': vec,
            'embedding_model': 'test-model',
        }
        for name, vec in vectors.items()
    ]

    # upsert: the collection is created with the call's settings, on the configured scope
    assert inst.upsert({'documents': documents}) == {'success': True, 'count': 3, 'skipped': 0}
    assert door.scopes == ['@team']
    assert door.collections['docs']['index'] == {'m': 16, 'ef_construction': 64}

    # stats: rows (three documents and the control row), documents, model and width
    assert inst.stats({}) == {'success': True, 'count': 4, 'document_count': 3, 'model': 'test-model', 'vector_size': 3}

    # objdir and list_documents
    assert inst.objdir({})['paths'] == {'/a': 'obj-a', '/b': 'obj-b', '/c': 'obj-c'}
    listing = inst.list_documents({'limit': 2})
    assert [row['object_id'] for row in listing['documents']] == ['obj-a', 'obj-b']
    assert (listing['total'], listing['has_more']) == (3, True)

    # get
    fetched = inst.get({'object_id': 'obj-b'})
    assert fetched['success'] is True and fetched['total'] == 1
    assert fetched['chunks'][0]['content'] == 'document b'

    # search: the bound embedder returns document c's vector, so c comes first
    inst.IGlobal.embed_query = lambda text: vectors['c']
    inst.IGlobal.embed_model_name = 'test-model'
    found = inst.search({'query': 'the third document', 'top_k': 2})
    assert found['results'][0]['metadata']['objectId'] == 'obj-c'
    assert found['results'][0]['score'] > 0.99

    # soft_delete and restore: the trash is told apart from an unknown document
    assert inst.soft_delete({'object_ids': ['obj-a']})['matched_chunks'] == 1
    assert 'soft-deleted; restore it' in inst.get({'object_id': 'obj-a'})['error']
    assert inst.objdir({})['paths'] == {'/b': 'obj-b', '/c': 'obj-c'}
    assert inst.restore({'object_ids': ['obj-a']})['matched_chunks'] == 1

    # delete: gone from the counts and the listing
    assert inst.delete({'object_ids': ['obj-c']}) == {'success': True, 'deleted_count': 1, 'object_ids': ['obj-c']}
    assert inst.stats({})['document_count'] == 2
    assert inst.get({'object_id': 'obj-c'})['error'] == "get: no document with object_id 'obj-c'"


def test_the_tools_answer_on_a_collection_with_two_setup_records(door, warnings, monkeypatch):
    # Before the doors get, delete and stats went on (stats left the model and width empty
    # and said why); only writes were refused. The two records are named once by the Store
    said: List[str] = []
    monkeypatch.setattr(document_store, 'warning', said.append)
    _stored(door, 2, 'a', 'b')
    inst = _instance(door)

    assert inst.get({'object_id': 'a'})['success'] is True
    assert inst.delete({'object_ids': ['b']}) == {'success': True, 'deleted_count': 1, 'object_ids': ['b']}
    assert inst.stats({}) == {'success': True, 'count': 3, 'document_count': 1, 'model': '', 'vector_size': 0}
    assert len(warnings) == 1 and "'docs' has 2 setup records" in warnings[0]
    assert len(said) == 1 and 'found 2, expected 1' in said[0]


def test_refused_tools_never_reach_the_door(door):
    inst = _instance(door, allow_write=False)
    write = {'documents': [{'content': 'x', 'object_id': 'a', 'embedding': [1.0], 'embedding_model': 'm'}]}

    assert 'rrvector.upsert is disabled' in inst.upsert(write)['error']
    assert 'rrvector.delete is disabled' in inst.delete({'object_ids': ['a']})['error']
    hidden = _instance(door, expose_tools=False)
    assert 'expose_tools=true' in hidden.stats({})['error']
    assert door.calls == [] and door.scopes == []


# ---- the IGlobal: configuration only ------------------------------------------------


def test_the_iglobal_holds_configuration_only():
    own = {name for name in vars(IGlobal) if not name.startswith('__') and name != '_abc_impl'}

    assert own == {'serverName', 'collection', 'expose_tools', 'allow_write', 'may_write', 'beginGlobal'}
    assert (IGlobal.serverName, IGlobal.collection, IGlobal.expose_tools, IGlobal.allow_write) == (
        'rrvector',
        '',
        False,
        False,
    )
    # The documents lane always writes: the node takes no connection that could withhold it
    assert IGlobal.may_write is True
    # No store cache, no store hook: the store is the instance's
    for name in ('_stores', 'store_for', '_open_store'):
        assert not hasattr(IGlobal, name), name


def test_the_iglobal_starts_on_a_scope_word_and_holds_only_the_table_and_the_tool_switches_after():
    glb = object.__new__(IGlobal)
    glb._config_restricted = {'scope': '@org', 'collection': ' docs ', 'expose_tools': True, 'allow_write': False}
    before = dict(vars(glb))

    glb.beginGlobal()

    assert vars(glb) == {**before, 'collection': 'docs', 'expose_tools': True, 'allow_write': False}


def test_the_table_is_the_controls_config():
    """The control's config holds the table (no longer a param), and a call cannot send it."""
    config = _resolve({'collection': 'team_docs'}).restricted(refuse_params=True)
    assert config.collection == 'team_docs'
    assert 'param' not in _service()['propertyDefinitions']['rrvector.collection']
    with pytest.raises(ConfigError):
        _resolve({}).overlay({'collection': 'other_table'})

    glb = object.__new__(IGlobal)
    glb._config_restricted = config
    glb.beginGlobal()
    assert glb.collection == 'team_docs'


@pytest.mark.parametrize('stored', ['absent', None, False, True], ids=['absent', 'none', 'false', 'true'])
def test_each_tool_switch_reads_through_the_resolved_view(stored):
    """As a control starts: absent and None take the schema's default, off; false and true are read as written."""
    config = {} if stored == 'absent' else {'expose_tools': stored, 'allow_write': stored}
    glb = object.__new__(IGlobal)
    glb._config_restricted = _resolve(config).restricted(refuse_params=True)
    glb.beginGlobal()
    assert (glb.expose_tools, glb.allow_write) == ((stored is True), (stored is True))


def test_an_absent_table_is_the_schemas_default():
    glb = object.__new__(IGlobal)
    glb._config_restricted = _resolve({}).restricted(refuse_params=True)
    glb.beginGlobal()
    assert glb.collection == 'rocketride'


@pytest.mark.parametrize('collection', [None, '', '   ', 'bad-name', '1abc', 'a' * 64, 7])
def test_an_absent_blank_or_invalid_table_fails_the_start(collection):
    """A view that gives no valid table name stops the control, naming the setting and never the value."""
    glb = object.__new__(IGlobal)
    glb._config_restricted = {'scope': '@org', 'collection': collection}
    with pytest.raises(ValueError, match='the Table setting') as raised:
        glb.beginGlobal()
    if isinstance(collection, str) and collection.strip():
        assert collection not in str(raised.value)
    assert glb.collection == ''


def test_a_calls_settings_cannot_reach_another_table(door):
    """The control's table decides: a call's settings naming another, as the old parameter did, reach nothing."""
    inst = _instance(door, collection='docs')
    # A call's settings that say otherwise
    inst._settings = {**SETTINGS, 'collection': 'other_table'}

    store = inst._store()
    assert store.collection == 'docs'
    inst.writeDocuments([_doc('a', _unit(1, 0))])
    assert 'other_table' not in door.collections and [row['chunkId'] for row in door._rows('docs')] == [0]


def test_the_tool_switches_are_the_controls_config():
    """The control's config holds both switches (no longer params), and a call cannot send them."""
    config = _resolve({'expose_tools': True, 'allow_write': True}).restricted(refuse_params=True)
    assert (config.expose_tools, config.allow_write) == (True, True)
    definitions = _service()['propertyDefinitions']
    for key in ('expose_tools', 'allow_write'):
        assert 'param' not in definitions[f'rrvector.{key}'], key
        with pytest.raises(ConfigError):
            _resolve({}).overlay({key: True})

    glb = object.__new__(IGlobal)
    glb._config_restricted = config
    glb.beginGlobal()
    assert (glb.expose_tools, glb.allow_write) == (True, True)


@pytest.mark.parametrize(
    'stored',
    [
        {'scope': '@org', 'collection': 'docs'},
        {'scope': '@org', 'collection': 'docs', 'expose_tools': None, 'allow_write': None},
        {'scope': '@org', 'collection': 'docs', 'expose_tools': False, 'allow_write': False},
        {'scope': '@org', 'collection': 'docs', 'expose_tools': 'true', 'allow_write': 1},
    ],
)
def test_the_tool_switches_are_off_unless_the_config_turns_them_on(stored):
    """Only an explicit true turns a switch on; absent, None or a truthy non-boolean keeps it off."""
    glb = object.__new__(IGlobal)
    glb._config_restricted = stored
    glb.beginGlobal()
    assert (glb.expose_tools, glb.allow_write) == (False, False)


def test_a_calls_settings_cannot_open_the_tools_or_turn_writes_on(door):
    """The control's switches decide: a call's settings that turn them on reach nothing."""
    inst = _instance(door, expose_tools=False, allow_write=False)
    # A call's settings that say otherwise, as a caller sending the old parameters would
    inst._settings = {**SETTINGS, 'expose_tools': True, 'allow_write': True}

    assert inst._collect_tool_methods() == {}
    assert 'expose_tools=true' in inst.stats({})['error']

    reader = _instance(door, expose_tools=True, allow_write=False)
    reader._settings = {**SETTINGS, 'expose_tools': True, 'allow_write': True}
    write = {'documents': [{'content': 'x', 'object_id': 'a', 'embedding': [1.0], 'embedding_model': 'm'}]}
    assert 'rrvector.upsert is disabled' in reader.upsert(write)['error']
    offered = set(reader._collect_tool_methods())
    assert 'search' in offered and not {'upsert', 'delete', 'soft_delete', 'restore'} & offered
    assert door.calls == []


@pytest.mark.parametrize('old', ['org', 'team', 'user'])
def test_the_iglobal_refuses_a_value_from_before_the_doors(old):
    """No rewriting and no advice of its own: refused, with every form the setting takes named.

    These three used to be told which word replaced them. Nothing converts a stored value any
    more, so they are simply not scope words -- and the sentence names @org, which is what the
    commonest of them has to become.
    """
    glb = object.__new__(IGlobal)
    glb._config_restricted = {'scope': old}

    with pytest.raises(ValueError, match='is not a scope word'):
        glb.beginGlobal()


def test_the_team_name_length_rule_runs_for_this_node_too():
    """The shared judge is this node's judge now, so its length rule is this node's rule.

    This node kept a copy of ``scope_problem`` with its own wording, and the copy had no length
    rule -- a name of any length was a scope word to it. The leaf's ``maxLength`` bounded the same
    names through the resolver, so nothing was open, but the rule itself did not run here. It does
    now: this is the path that does not go through the resolver, so the validator's own rule is the
    only thing that can refuse it.
    """
    glb = object.__new__(IGlobal)
    glb._config_restricted = {'scope': '@' + 'a' * 65, 'collection': 'docs'}

    with pytest.raises(ValueError, match='at most 64 characters'):
        glb.beginGlobal()

    # And the longest name a team that exists can have is taken, so the rule is a limit and not a ban (the start
    # also reads the table, which is the node's setting: a valid one, so only the scope is under test)
    glb = object.__new__(IGlobal)
    glb._config_restricted = {'scope': '@' + 'a' * 64, 'collection': 'docs'}
    glb.beginGlobal()


def test_the_instance_inherits_lanes_and_tools_from_the_store_base():
    assert issubclass(IInstance, StoreInstanceBase)
    for name in ('writeQuestions', 'writeDocuments', 'renderObject', 'search', 'upsert', 'delete'):
        assert name not in vars(IInstance)
    assert set(vars(IInstance)) & {'_store', '_require_store_open'} == {'_store', '_require_store_open'}


# ---- no connection in the node ------------------------------------------------------


@pytest.mark.parametrize('name', ['IGlobal.py', 'IInstance.py', 'IValidator.py', 'rocketride_vector.py', '__init__.py'])
def test_no_driver_dsn_or_environment_in_the_node(name):
    source = (_NODE_DIR / name).read_text(encoding='utf-8')
    imports = [line for line in source.splitlines() if re.match(r'\s*(import|from)\s', line)]
    for module in ('psycopg2', 'pgvector', 'rocketride_db', 'depends', 'os'):
        assert not any(re.search(rf'\b{module}\b', line) for line in imports), f'{name} imports {module}'
    for read in ('environ', 'getenv', 'resolve_rocketride_dsn'):
        assert read not in source, f'{name} reads {read}'
    assert not (_NODE_DIR / 'requirements.txt').exists()


# ---- the schema: per-call parameters and the scope ----------------------------------


def test_the_store_settings_are_per_call_parameters_and_the_scope_and_table_are_not():
    definitions = _service()['propertyDefinitions']

    for key in ('score', 'similarity', 'hnsw_m', 'hnsw_ef_construction'):
        assert definitions[f'rrvector.{key}'].get('param') is True, key
    for key in ('scope', 'collection'):
        assert 'param' not in definitions[f'rrvector.{key}'], key
    assert 'rrvector.target' not in definitions
    assert 'rrvector.target' not in _service()['properties']


def test_the_config_defaults_serve_a_call_that_sets_nothing():
    config = _resolve({})

    assert {
        key: config[key] for key in ('collection', 'score', 'similarity', 'hnsw_m', 'hnsw_ef_construction', 'scope')
    } == {
        'collection': 'rocketride',
        'score': 0.5,
        'similarity': 'cosine',
        'hnsw_m': 16,
        'hnsw_ef_construction': 64,
        'scope': '@org',
    }
    assert config['expose_tools'] is False and config['allow_write'] is False


def test_a_call_overrides_the_store_settings_but_never_the_scope_or_the_table(door):
    config = _resolve({'collection': 'base'})

    call = config.overlay({'similarity': 'l2', 'hnsw_m': 32, 'score': 0.9})
    store = Store(door, call)
    assert (store.collection, store.metric, store.hnsw_m, store.threshold_search) == ('base', 'l2', 32, 0.9)

    with pytest.raises(ConfigError, match='scope'):
        config.overlay({'scope': '@team'})
    with pytest.raises(ConfigError, match='collection'):
        config.overlay({'collection': 'calls'})


def test_the_schema_bounds_the_hnsw_parameters():
    with pytest.raises(ConfigError, match='hnsw_m'):
        _resolve({'hnsw_m': 1})
    with pytest.raises(ConfigError, match='hnsw_ef_construction'):
        _resolve({'hnsw_ef_construction': 1001})


def test_the_target_field_is_gone():
    with pytest.raises(ConfigError, match='target'):
        _resolve({'target': 't-1'})


def test_the_scope_pattern_is_the_validators():
    scope = _service()['propertyDefinitions']['rrvector.scope']

    assert scope['pattern'] == door_scope_words.SCOPE_PATTERN
    assert scope['default'] == '@org' and scope['type'] == 'string'


@pytest.mark.parametrize(
    'word', ['', '@org', '@ORG', '@team', '@Team', '@me', '@Development', '@my team', '@users', '=team/t1', '=Team/t-1']
)
def test_the_scope_pattern_takes_the_resolvers_words(word):
    assert re.fullmatch(_service()['propertyDefinitions']['rrvector.scope']['pattern'], word)
    assert validator.scope_problem(word) is None


@pytest.mark.parametrize(
    'value',
    [
        'org',
        'team',
        'user',
        'ORG',
        '@spec',
        '@Public',
        '@user',
        '=user/u1',
        '=org/o1',
        '=team/',
        '=team/a/b',
        '=team/.x',
        '@a/b',
        '@',
        '@=x',
        ' @org',
    ],
)
def test_the_scope_pattern_refuses_old_values_and_non_words(value):
    assert not re.fullmatch(_service()['propertyDefinitions']['rrvector.scope']['pattern'], value)
    assert validator.scope_problem(value) is not None


def test_the_services_file_has_no_legacy_section():
    """The old-format section is gone: no pipeline is converted any more."""
    assert 'legacy' not in _service()


# ---- the save-time check -------------------------------------------------------------


def _validate(conn_config, monkeypatch, syntaxOnly=False) -> List[str]:
    seen: List[str] = []
    monkeypatch.setattr(validator, 'warning', seen.append)
    v = validator.IValidator()
    v.glb = SimpleNamespace(logicalType='rocketride.rocketride_vector', connConfig=conn_config)
    v.validateConfig(syntaxOnly)
    return seen


def test_the_validator_accepts_the_defaults(monkeypatch):
    assert _validate({}, monkeypatch) == []


@pytest.mark.parametrize('syntax_only', [False, True])
def test_the_validator_reports_a_bad_table(monkeypatch, syntax_only):
    (warning,) = _validate({'collection': 'bad-name'}, monkeypatch, syntax_only)
    assert 'Table name' in warning


@pytest.mark.parametrize('old', ['org', 'team', 'user'])
def test_a_value_from_before_the_doors_is_refused_while_the_config_resolves(monkeypatch, old):
    """These reach the person as the leaf's own sentence, from the resolver, before this validator.

    The scope leaf carries the pattern in its schema, and the resolver holds a value to it while
    resolving the config -- which is before a validator is asked anything. So an old value is no
    longer a warning naming its replacement: it is a refusal naming every form the setting takes.
    """
    with pytest.raises(ConfigError, match=r'"scope" must be @org \(the default\)'):
        _validate({'scope': old}, monkeypatch)


def test_the_validator_takes_a_team_by_id_and_refuses_another_identity(monkeypatch):
    # =team/<tid> is a scope; before, it was refused here
    assert _validate({'scope': '=team/t-1'}, monkeypatch) == []
    # And another identity is refused by the leaf's pattern as the config resolves, which is before
    # this validator is reached -- so it is an error now rather than a warning
    with pytest.raises(ConfigError, match=r'"scope" must be @org \(the default\)'):
        _validate({'scope': '=user/u-1'}, monkeypatch)
