# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Atlas store's setup record is written with all its fields, so the next batch reads it back.

The node's own Store runs on a stood-in collection that keeps what is inserted and returns it to find().
"""

import importlib
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from ai.common.schema import Doc, DocMetadata
from ai.common.store import CONTROL_OBJECT_ID


class _Cursor(list):
    """A find() result that takes skip()/limit() like a pymongo cursor."""

    def skip(self, n):
        return _Cursor(self[n:])

    def limit(self, n):
        return _Cursor(self[:n])


class _Collection:
    """Keeps inserted documents; find() matches on meta.objectId only."""

    def __init__(self):
        self.documents = []

    def insert_many(self, documents):
        self.documents.extend(documents)

    def delete_many(self, _filter):
        pass

    def find(self, conditions):
        wanted = conditions.get('meta.objectId', {}).get('$in')
        return _Cursor(d for d in self.documents if wanted is None or d['meta']['objectId'] in wanted)


def test_setup_record_reads_back_for_the_next_batch(monkeypatch):
    pytest.importorskip('pymongo')
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_args: None))
    driver = importlib.import_module('nodes.store_atlas.atlas')

    collection = _Collection()
    database = MagicMock()
    database.__getitem__.return_value = collection
    database.list_collection_names.return_value = ['col']
    client = MagicMock()
    client.__getitem__.return_value = database
    store = driver.Store('mongodb', {'database': 'db', 'collection': 'col', 'score': 0.5}, {}, client)

    control = Doc(
        page_content='',
        metadata=DocMetadata(objectId=CONTROL_OBJECT_ID, chunkId=0, vectorSize=1536, modelName='m', isDeleted=True),
    )
    control.embedding = [0.0] * 1536
    store.addChunks([control], checkCollection=False)

    assert store._checkCollectionExists()
    assert (store.vectorSize, store.modelName) == (1536, 'm')
