# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""store_chroma render: a document's chunks joined back in order.

render asked ``get`` for the documents only, then read each chunk's place
from ``results['metadatas']``, which Chroma leaves None when ``include`` does
not name it, and read ``chunkId`` as an attribute of what is a dict. Every
render failed on its first chunk. The collection is a fake with the client's
``get``: it returns only what ``include`` names, as the server does.
"""

from __future__ import annotations

import pytest

from ..render_memory import render_with_peak
from .test_convert_filter_explicit_none import _load_store_class


class _FakeCollection:
    """A chromadb Collection reduced to the ``get`` render calls."""

    def __init__(self, rows):
        # {id: (metadata, document)}
        self.rows = rows
        self.includes = []

    def get(self, ids=None, where=None, limit=None, offset=None, where_document=None, include=None):
        self.includes.append(list(include or []))

        def matches(meta, clause):
            if '$and' in clause:
                return all(matches(meta, child) for child in clause['$and'])
            field, condition = next(iter(clause.items()))
            value = meta.get(field)
            if '$eq' in condition:
                return value == condition['$eq']
            if '$gte' in condition:
                return value is not None and value >= condition['$gte']
            if '$lt' in condition:
                return value is not None and value < condition['$lt']
            raise AssertionError(f'unexpected clause {clause}')

        # Chroma gives no order: the hits come back reversed
        hits = [(row_id, row) for row_id, row in self.rows.items() if matches(row[0], where)][::-1]
        if limit is not None:
            hits = hits[:limit]
        named = include or ['metadatas', 'documents']
        return {
            'ids': [row_id for row_id, _ in hits],
            'metadatas': [dict(row[0]) for _, row in hits] if 'metadatas' in named else None,
            'documents': [row[1] for _, row in hits] if 'documents' in named else None,
            'embeddings': None,
            'uris': None,
            'data': None,
            'included': list(named),
        }


def _chunks(object_id, texts):
    return {f'{object_id}-{i}': ({'objectId': object_id, 'chunkId': i}, text) for i, text in enumerate(texts)}


@pytest.fixture()
def store():
    """The driver on a fake collection holding a (five chunks) and b (one)."""
    store_cls = _load_store_class()
    driver = store_cls.__new__(store_cls)  # no connection: render uses the collection object only
    driver.client = None
    driver.collectionObj = _FakeCollection(
        {**_chunks('a', ['The ', 'quick ', 'brown ', 'fox ', 'jumps']), **_chunks('b', ['other'])}
    )
    driver.doesCollectionExist = lambda modelName=None: True
    driver.renderChunkSize = 2
    return driver


def test_render_joins_a_documents_chunks_in_order_one_group_at_a_time(store):
    """Each group of renderChunkSize chunks is joined in chunk order, whatever order Chroma returns them in."""
    out = []
    store.render('a', out.append)

    assert out == ['The quick ', 'brown fox ', 'jumps']
    # The metadata that places each chunk is asked for with the documents
    assert all({'metadatas', 'documents'} <= set(named) for named in store.collectionObj.includes)


def test_render_of_another_document_reads_only_its_own_chunks(store):
    out = []
    store.render('b', out.append)

    assert out == ['other']


def test_render_of_an_unknown_document_calls_back_nothing(store):
    out = []
    store.render('never-stored', out.append)

    assert out == []


def test_render_holds_only_the_chunks_it_read(store):
    """A three-chunk render at the real renderChunkSize holds memory for three chunks, not 32M slots."""
    store.collectionObj = _FakeCollection(_chunks('c', ['one ', 'two ', 'three']))
    store.renderChunkSize = type(store).renderChunkSize

    out, peak = render_with_peak(store, 'c')

    assert out == ['one two three']
    assert peak < 1024 * 1024
