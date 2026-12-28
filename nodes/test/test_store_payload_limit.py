# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Regression tests for R15-C07-01-b2: vector store payload_limit batching.

store_qdrant, store_chroma, store_atlas, store_elasticsearch, and store_pinecone
previously measured each chunk with shallow ``sys.getsizeof()`` (48-184 bytes),
making their 32 MiB ``payload_limit`` flush guard unreachable before the point
count cap. These tests verify all five drivers flush before exceeding
``payload_limit`` using serialized wire-size estimation and handle single
oversized chunks without empty flushes.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from ai.common.schema import Doc, DocMetadata
from ai.common.store.document_store import DocumentStoreBase

_NODES = Path(__file__).resolve().parents[1] / 'src' / 'nodes'


def _load_driver(monkeypatch: pytest.MonkeyPatch, node: str, driver: str, stubbed: tuple[str, ...]):
    """Load a store driver from source with its client library and ``depends`` stubbed."""
    for name in ('depends', *stubbed):
        monkeypatch.setitem(sys.modules, name, MagicMock())
    package = f'_payload_limit_{node}'
    package_module = types.ModuleType(package)
    package_module.__path__ = [str(_NODES / node)]
    monkeypatch.setitem(sys.modules, package, package_module)
    spec = importlib.util.spec_from_file_location(f'{package}.{driver}', _NODES / node / f'{driver}.py')
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


def _make_chunks(sizes: list[int], dims: int = 64) -> list[Doc]:
    """Build chunks with specified ASCII text sizes and float embeddings."""
    vec = [0.123456] * dims
    return [
        Doc(
            page_content='X' * size,
            metadata=DocMetadata(objectId='obj-1', nodeId='n1', parent='/doc', chunkId=idx, isDeleted=False),
            embedding=list(vec),
            embedding_model='text-embedding-3-small',
        )
        for idx, size in enumerate(sizes)
    ]


def _qdrant(monkeypatch: pytest.MonkeyPatch, limit: int):
    stubbed = (
        'qdrant_client',
        'qdrant_client.http',
        'qdrant_client.http.models',
        'qdrant_client.models',
        'qdrant_client.conversions',
    )
    module = _load_driver(monkeypatch, 'store_qdrant', 'qdrant', stubbed)

    class _PointStruct:
        def __init__(self, id, vector, payload):
            self.id = id
            self.vector = vector
            self.payload = payload

    class _PointsList:
        def __init__(self, points):
            self.points = points

    class _UpsertOperation:
        def __init__(self, upsert):
            self.upsert = upsert

    monkeypatch.setattr(module, 'PointStruct', _PointStruct)
    monkeypatch.setattr(module.models, 'PointsList', _PointsList)
    monkeypatch.setattr(module.models, 'UpsertOperation', _UpsertOperation)

    batches: list[list[tuple[int, int]]] = []
    store = module.Store.__new__(module.Store)
    store.collection = 'test'
    store.payload_limit = limit
    store.client = MagicMock()

    def _batch_update(collection_name, update_operations):
        for op in update_operations:
            if isinstance(op, _UpsertOperation):
                batch = []
                for pt in op.upsert.points:
                    raw = {
                        'id': pt.id,
                        'vector': pt.vector,
                        'payload': {
                            'content': pt.payload['content'],
                            'meta': pt.payload['meta'].model_dump(mode='json'),
                        },
                    }
                    batch.append((pt.payload['meta'].chunkId, len(json.dumps(raw).encode('utf-8'))))
                batches.append(batch)

    store.client.batch_update_points.side_effect = _batch_update
    return store, batches


def _chroma(monkeypatch: pytest.MonkeyPatch, limit: int):
    stubbed = ('chromadb', 'chromadb.api', 'chromadb.api.models', 'chromadb.api.models.Collection', 'chromadb.config')
    module = _load_driver(monkeypatch, 'store_chroma', 'chroma', stubbed)
    batches: list[list[tuple[int, int]]] = []
    store = module.Store.__new__(module.Store)
    store.collection = 'test'
    store.payload_limit = limit
    store.collectionObj = MagicMock()

    def _upsert(ids, embeddings, metadatas, documents):
        batch = []
        for uid, emb, meta, doc in zip(ids, embeddings, metadatas, documents):
            raw = {'id': uid, 'embedding': emb, 'metadata': meta, 'document': doc}
            batch.append((meta['chunkId'], len(json.dumps(raw).encode('utf-8'))))
        batches.append(batch)

    store.collectionObj.upsert.side_effect = _upsert
    return store, batches


def _atlas(monkeypatch: pytest.MonkeyPatch, limit: int):
    stubbed = ('pymongo', 'pymongo.collection', 'pymongo.database', 'pymongo.errors', 'pymongo.operations')
    module = _load_driver(monkeypatch, 'store_atlas', 'atlas', stubbed)
    batches: list[list[tuple[int, int]]] = []
    store = module.Store.__new__(module.Store)
    store.collection = MagicMock()
    store.payload_limit = limit

    def _insert_many(documents):
        batch = [(doc['meta']['chunkId'], len(json.dumps(doc, default=str).encode('utf-8'))) for doc in documents]
        batches.append(batch)

    store.collection.insert_many.side_effect = _insert_many
    return store, batches


def _elasticsearch(monkeypatch: pytest.MonkeyPatch, limit: int):
    stubbed = ('elasticsearch', 'elasticsearch.helpers')
    module = _load_driver(monkeypatch, 'store_elasticsearch', 'elasticsearch_store', stubbed)
    batches: list[list[tuple[int, int]]] = []

    def _bulk(client, actions):
        batch = [
            (act['_source']['meta']['chunkId'], len(json.dumps(act, default=str).encode('utf-8'))) for act in actions
        ]
        batches.append(batch)

    monkeypatch.setattr(module, 'bulk', _bulk)
    store = module.Store.__new__(module.Store)
    store.index = 'test-index'
    store.payload_limit = limit
    store.client = MagicMock()
    return store, batches


def _pinecone(monkeypatch: pytest.MonkeyPatch, limit: int):
    stubbed = ('pinecone', 'pinecone.grpc')
    module = _load_driver(monkeypatch, 'store_pinecone', 'pinecone', stubbed)
    batches: list[list[tuple[int, int]]] = []
    store = module.Store.__new__(module.Store)
    store.collection = 'test-index'
    store.payload_limit = limit
    store.client = MagicMock()
    store._index_lock = threading.Lock()
    store._opened_index = None
    store.remove = MagicMock()

    def _upsert(vectors):
        batch = [(vec['metadata']['chunkId'], len(json.dumps(vec, default=str).encode('utf-8'))) for vec in vectors]
        batches.append(batch)

    store.client.Index.return_value.upsert.side_effect = _upsert
    return store, batches


_DRIVERS = {
    'store_qdrant': _qdrant,
    'store_chroma': _chroma,
    'store_atlas': _atlas,
    'store_elasticsearch': _elasticsearch,
    'store_pinecone': _pinecone,
}


@pytest.mark.parametrize('driver_name', sorted(_DRIVERS))
def test_payload_limit_flushes_before_exceeding_limit(monkeypatch: pytest.MonkeyPatch, driver_name: str):
    """20 x 20 KiB chunks (~430 KiB total) flush in multiple batches each <= 100 KiB."""
    limit = 100 * 1024
    store, batches = _DRIVERS[driver_name](monkeypatch, limit)
    chunks = _make_chunks([20 * 1024] * 20, dims=64)

    store.addChunks(chunks, checkCollection=False)

    assert len(batches) >= 5, f'{driver_name} should flush multiple batches, got {len(batches)}'
    for idx, batch in enumerate(batches):
        assert len(batch) > 0, f'{driver_name} emitted an empty batch at index {idx}'
        batch_bytes = sum(nbytes for _, nbytes in batch)
        assert batch_bytes <= limit, f'{driver_name} batch[{idx}] = {batch_bytes} B > {limit} B'
    written_ids = [chunk_id for batch in batches for chunk_id, _ in batch]
    assert written_ids == list(range(20))


@pytest.mark.parametrize('driver_name', sorted(_DRIVERS))
def test_single_oversized_chunk_flushes_without_empty_batch(monkeypatch: pytest.MonkeyPatch, driver_name: str):
    """A single chunk larger than payload_limit flushes alone without emitting empty batches."""
    limit = 50 * 1024
    store, batches = _DRIVERS[driver_name](monkeypatch, limit)
    chunks = _make_chunks([10 * 1024, 80 * 1024, 10 * 1024], dims=16)

    store.addChunks(chunks, checkCollection=False)

    assert [[cid for cid, _ in batch] for batch in batches] == [[0], [1], [2]]


def test_estimate_payload_bytes_accounts_for_content_metadata_and_embedding():
    """Verify estimatePayloadBytes reflects content UTF-8/JSON size, metadata, and embedding dimensions."""
    small = DocumentStoreBase.estimatePayloadBytes(
        content='hello',
        metadata=DocMetadata(objectId='o1', chunkId=0),
        embedding=[0.1] * 8,
    )
    large_text = DocumentStoreBase.estimatePayloadBytes(
        content='A' * (200 * 1024),
        metadata=DocMetadata(objectId='o1', chunkId=0),
        embedding=[0.1] * 8,
    )
    large_vec = DocumentStoreBase.estimatePayloadBytes(
        content='hello',
        metadata={'objectId': 'o1', 'chunkId': 0},
        embedding=[0.1] * 1536,
    )
    non_ascii = DocumentStoreBase.estimatePayloadBytes(
        content='\u4e2d' * 1000,
        metadata={'objectId': 'o1', 'chunkId': 0},
        embedding=[0.1] * 8,
    )

    assert large_text - small >= 200 * 1024 - len('hello')
    assert large_vec - small >= (1536 - 8) * 20
    assert non_ascii >= len(('\u4e2d' * 1000).encode('utf-8'))

    # Worst-case 24-char scientific floats + JSON separators + array delimiters never undercount
    worst_vec = [1.0] + [-1.2345678901234567e-104] * 1535
    est_vec = DocumentStoreBase.estimatePayloadBytes(embedding=worst_vec, overhead=0)
    assert est_vec >= len(json.dumps(worst_vec))
    assert est_vec >= len(json.dumps(worst_vec, separators=(',', ':')))


def test_no_store_uses_sys_getsizeof_with_payload_limit():
    """None of the five legacy vector stores use shallow sys.getsizeof() for payload_limit."""
    files = [
        _NODES / 'store_qdrant' / 'qdrant.py',
        _NODES / 'store_chroma' / 'chroma.py',
        _NODES / 'store_atlas' / 'atlas.py',
        _NODES / 'store_elasticsearch' / 'elasticsearch_store.py',
        _NODES / 'store_pinecone' / 'pinecone.py',
    ]
    for path in files:
        text = path.read_text(encoding='utf-8')
        assert 'sys.getsizeof(' not in text, f'{path.name} still calls sys.getsizeof()'
