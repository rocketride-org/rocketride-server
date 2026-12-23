# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A write to store_chroma reports the objects it found in the trash, and the tools it cannot back stay off.

The engine ships the http-only client, so the collection is the fake of ``test_mark_deleted`` with the
two calls a write adds. The same behaviour on a real server is in ``test_store_chroma_live.py``.
"""

from __future__ import annotations

import pytest

from ai.common.schema import Doc, DocMetadata

from .test_convert_filter_explicit_none import _load_store_class
from .test_mark_deleted import _FakeCollection


class _WritableCollection(_FakeCollection):
    """The fake collection with ``upsert`` and the replacing ``delete``; its reads can be made to fail."""

    fail_get = False

    def get(self, *args, **kwargs):
        """Answer like the client, or refuse."""
        if self.fail_get:
            raise RuntimeError('get refused')
        return super().get(*args, **kwargs)

    def upsert(self, ids, embeddings=None, metadatas=None, documents=None):
        """Write each record under its ID."""
        self.rows.update(zip(ids, (dict(meta) for meta in metadatas)))

    def delete(self, ids=None, where=None):
        """Drop the records of the objects a write starts over."""
        gone = {clause['objectId'] for clause in where.get('$or', [where])}
        self.rows = {key: meta for key, meta in self.rows.items() if meta['objectId'] not in gone}


@pytest.fixture()
def store():
    """The driver on an empty, writable fake collection that already exists."""
    store_cls = _load_store_class()
    driver = store_cls.__new__(store_cls)
    driver.client = None
    driver.collectionObj = _WritableCollection({})
    driver.createCollection = lambda chunks: True
    return driver


def _chunks(object_id, chunk_ids, deleted=False):
    """Build one embedded chunk per chunk ID."""
    return [
        Doc(
            page_content='text',
            metadata=DocMetadata(objectId=object_id, chunkId=chunk_id, parent='/p', isDeleted=deleted),
            embedding=[1.0, 0.0],
        )
        for chunk_id in chunk_ids
    ]


def test_a_write_names_its_objects_that_were_in_the_trash(store):
    """Only the batch's own trashed objects are named, in batch order, and their new chunks are live."""
    # More trashed chunks than one read returns, so 'b' is found only by asking again without 'a'
    store.addChunks(_chunks('a', range(150), deleted=True) + _chunks('b', [0], deleted=True))
    store.addChunks(_chunks('b ', [0], deleted=True) + _chunks('live', [0]))

    assert store.addChunks(_chunks('live', [1]) + _chunks('b', [0]) + _chunks('a', [0]), reportTrash=True) == ['b', 'a']
    live = [meta['objectId'] for meta in store.collectionObj.rows.values() if not meta['isDeleted']]
    assert sorted(live) == ['a', 'b', 'live', 'live']


def test_a_write_with_nothing_in_the_trash_costs_one_read(store):
    """An empty list says the trash was checked; it takes a single get."""
    assert store.addChunks(_chunks('a', [0, 1]) + _chunks('b', [0]), reportTrash=True) == []
    assert len(store.collectionObj.get_calls) == 1


def test_a_data_lane_write_does_not_read_the_trash(store):
    """The lane has no use for the answer, so it does not pay the get."""
    store.addChunks(_chunks('a', [0], deleted=True))
    assert store.addChunks(_chunks('a', [0])) is None
    assert store.collectionObj.get_calls == []


def test_a_failed_trash_read_does_not_fail_the_write(store):
    """The report is lost (None: not checked), the chunk is written."""
    store.collectionObj.fail_get = True
    assert store.addChunks(_chunks('a', [0]), reportTrash=True) is None
    assert len(store.collectionObj.rows) == 1


def test_listing_and_purge_are_not_offered(store):
    """Chroma deletes by filter in two steps and cannot group records, so the driver claims neither."""
    assert store.exact_object_match is True
    assert store.supports_purge is False
    assert store.supports_document_listing is False
