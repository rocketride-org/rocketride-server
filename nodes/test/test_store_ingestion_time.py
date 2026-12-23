# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The time a store records with each new chunk (``ingestedAt``), driver by driver.

A driver either stores the batch's time with every chunk of the batch, or says it does not
(``records_ingestion_time`` off) and stores none, not even one a document brings along. Each driver is
loaded from source on a stand-in client and only what it sends to be stored is read. What a store keeps
of it is in ``store_qdrant`` and ``store_atlas/test_list_and_purge.py`` and in the live tests of
``store_milvus`` and ``store_chroma``.
"""

import contextlib
import re
import sys
import time
import types
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from ai.common.schema import Doc, DocMetadata
from ai.common.store import CONTROL_OBJECT_ID, DocumentStoreBase

from .test_store_object_batches import _DRIVERS, _load_driver


def _bare(module, **attributes):
    """Return the module's Store without its constructor, which would connect."""
    store = module.Store.__new__(module.Store)
    store.collection = 'test'
    store.payload_limit = 1 << 30
    for name, value in attributes.items():
        setattr(store, name, value)
    return store


def _chroma(monkeypatch):
    """store_chroma, and its writes."""
    module = _load_driver(monkeypatch, 'store_chroma', 'chroma', ('chromadb',))
    store = _bare(module, collectionObj=MagicMock())
    written = []
    # Copied as they are sent: the driver clears its lists after each request
    store.collectionObj.upsert.side_effect = lambda metadatas, **kwargs: written.extend(map(dict, metadatas))
    return store, lambda: written


def _astra(monkeypatch):
    """store_astra, and its writes."""
    stubs = ('astrapy', 'astrapy.data_types', 'astrapy.info', 'astrapy.exceptions')
    module = _load_driver(monkeypatch, 'store_astra', 'astra_db', stubs)
    monkeypatch.setattr(module, 'DataAPIVector', list)
    store = _bare(module, collection=MagicMock())
    store.collection.find.return_value = []
    return store, lambda: [
        document['meta'] for call in store.collection.insert_many.call_args_list for document in call.args[0]
    ]


def _atlas(monkeypatch):
    """store_atlas, and its writes."""
    stubs = (
        'pymongo',
        'pymongo.collation',
        'pymongo.collection',
        'pymongo.database',
        'pymongo.errors',
        'pymongo.operations',
    )
    module = _load_driver(monkeypatch, 'store_atlas', 'atlas', stubs)
    store = _bare(module, collection=MagicMock())
    return store, lambda: [call.args[1]['meta'] for call in module.ReplaceOne.call_args_list]


def _qdrant(monkeypatch):
    """store_qdrant, and its writes."""
    stubs = ('qdrant_client', 'qdrant_client.conversions', 'qdrant_client.http', 'qdrant_client.models')
    module = _load_driver(monkeypatch, 'store_qdrant', 'qdrant', stubs)
    store = _bare(module, client=MagicMock())
    return store, lambda: [call.kwargs['payload']['meta'] for call in module.PointStruct.call_args_list]


def _milvus(monkeypatch):
    """store_milvus, and its writes."""
    store, _ = _DRIVERS['store_milvus'](monkeypatch)
    return store, lambda: [row['meta'] for call in store.client.upsert.call_args_list for row in call.kwargs['data']]


def _pinecone(monkeypatch):
    """store_pinecone, and its writes."""
    store, _ = _DRIVERS['store_pinecone'](monkeypatch)
    upsert = store.client.Index.return_value.upsert
    return store, lambda: [vector['metadata'] for call in upsert.call_args_list for vector in call.kwargs['vectors']]


def _weaviate(monkeypatch):
    """store_weaviate, and its writes."""
    store, _ = _DRIVERS['store_weaviate'](monkeypatch)
    batch = store.collectionObj.batch.dynamic.return_value.__enter__.return_value
    return store, lambda: [call.kwargs['properties'] for call in batch.add_object.call_args_list]


def _postgres(monkeypatch):
    """store_postgres, and the columns it writes."""
    store, _ = _DRIVERS['store_postgres'](monkeypatch)
    cursor = MagicMock()
    store._transaction = lambda: contextlib.nullcontext(cursor)

    def written():
        """Return each INSERT as a dict of its columns."""
        inserts = [call.args for call in cursor.execute.call_args_list if call.args[0].startswith('INSERT')]
        return [dict(zip(re.search(r'\(([^)]*)\)', sql).group(1).split(', '), values)) for sql, values in inserts]

    return store, written


def _rocketride_vector(monkeypatch):
    """rocketride_vector, and the chunks it sends to the server."""
    store, _ = _DRIVERS['rocketride_vector'](monkeypatch)
    return store, lambda: [chunk for chunks in store.door.upserts for chunk in chunks]


def _elasticsearch(monkeypatch):
    """store_elasticsearch, and its writes."""
    module = _load_driver(
        monkeypatch, 'store_elasticsearch', 'elasticsearch_store', ('elasticsearch', 'elasticsearch.helpers')
    )
    store = _bare(module, index='test', client=MagicMock())
    return store, lambda: [action['_source']['meta'] for call in module.bulk.call_args_list for action in call.args[1]]


_RECORDING = {
    'store_astra': _astra,
    'store_atlas': _atlas,
    'store_chroma': _chroma,
    'store_milvus': _milvus,
    'store_pinecone': _pinecone,
    'store_qdrant': _qdrant,
}
# Their tables, collections and mappings have a fixed list of fields, and this one is not in it
_NOT_RECORDING = {
    'rocketride_vector': _rocketride_vector,
    'store_elasticsearch': _elasticsearch,
    'store_postgres': _postgres,
    'store_weaviate': _weaviate,
}


def _chunk(object_id, chunk_id, **extra):
    """Build one embedded chunk; ``extra`` is metadata a producer added."""
    return Doc(
        page_content='text',
        metadata=DocMetadata(objectId=object_id, chunkId=chunk_id, parent='/p', isDeleted=False, **extra),
        embedding=[1.0, 0.0],
    )


@pytest.mark.parametrize('node', sorted(_RECORDING))
def test_each_batch_is_stored_with_one_time_of_its_own(monkeypatch, node):
    """Every chunk of one addChunks carries the same time, the next call another, and the clock is read once per call."""
    store, written = _RECORDING[node](monkeypatch)
    times = iter(['first', 'second'])
    store.ingestionTime = lambda: next(times)
    # More chunks than the largest request any driver sends, so the batch goes out in several
    store.addChunks([_chunk('a', n) for n in range(600)] + [_chunk('b', 0)], checkCollection=False)
    store.addChunks([_chunk('a', 601)], checkCollection=False)

    stored = {(meta['objectId'], meta['chunkId']): meta['ingestedAt'] for meta in written()}
    assert len(stored) == 602
    assert stored.pop(('a', 601)) == 'second'
    assert set(stored.values()) == {'first'}
    assert store.records_ingestion_time is True


@pytest.mark.parametrize('node', sorted(_RECORDING))
def test_a_time_the_document_brings_is_replaced(monkeypatch, node):
    """A document read out of another store keeps its own time in the pipeline; this store writes its own."""
    store, written = _RECORDING[node](monkeypatch)
    store.ingestionTime = lambda: 'server'
    chunk = _chunk('a', 0, ingestedAt='caller')
    store.addChunks([chunk], checkCollection=False)
    assert [meta['ingestedAt'] for meta in written()] == ['server']
    assert chunk.metadata.ingestedAt == 'caller'  # another store may be writing the same document


@pytest.mark.parametrize('node', sorted(_RECORDING))
def test_the_control_row_carries_no_time(monkeypatch, node):
    """The collection's setup record is written as before."""
    store, written = _RECORDING[node](monkeypatch)
    store.addChunks([_chunk(CONTROL_OBJECT_ID, 0)], checkCollection=False)
    [meta] = written()
    assert 'ingestedAt' not in meta


@pytest.mark.parametrize('node', sorted(_NOT_RECORDING))
def test_a_store_that_cannot_take_the_field_says_so_and_never_sends_it(monkeypatch, node):
    """Not even a time the document brings: Weaviate would add a property to the collection for it."""
    store, written = _NOT_RECORDING[node](monkeypatch)
    store.addChunks([_chunk('a', 0, ingestedAt='caller')], checkCollection=False)
    [stored] = written()
    assert stored['objectId'] == 'a'
    assert 'ingestedat' not in {name.lower() for name in stored}
    assert store.records_ingestion_time is False


def test_the_opensearch_lane_leaves_out_a_time_the_document_brings(monkeypatch):
    """It writes the whole metadata and not a list of fields, so everything else a producer added stays."""
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=lambda *args, **kwargs: None))
    from nodes.store_elasticsearch.IInstance import IInstance

    lane, client = IInstance.__new__(IInstance), MagicMock()
    lane._os_get_client = lambda: client
    lane._os_get_index = lambda: 'test'
    lane._os_get_vector_dim = lambda: 2
    chunk = _chunk('a', 0, ingestedAt='caller', author='x')
    lane._os_write_documents_vector([chunk])
    stored = client.upsert_vector_document.call_args.kwargs['metadata']
    assert (stored['objectId'], stored['author'], 'ingestedAt' in stored) == ('a', 'x', False)
    assert chunk.metadata.ingestedAt == 'caller'


def test_the_time_is_utc_whatever_the_zone_of_the_server(monkeypatch):
    """A fixed-width UTC text, so two of them compare as times."""
    if not hasattr(time, 'tzset'):
        pytest.skip('this system cannot change its zone')
    with monkeypatch.context() as zone:
        zone.setenv('TZ', 'Asia/Kolkata')
        time.tzset()
        before, text, after = datetime.now(timezone.utc), DocumentStoreBase.ingestionTime(), datetime.now(timezone.utc)
    time.tzset()
    assert re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z', text)
    taken = datetime.fromisoformat(text.replace('Z', '+00:00'))
    assert before - timedelta(milliseconds=1) <= taken <= after


def test_only_the_literal_true_declares_it():
    """A driver that says nothing records nothing."""
    assert DocumentStoreBase.records_ingestion_time is False
    assert types.SimpleNamespace(**DocumentStoreBase.storedMetadata({'objectId': 'a'}, 't')).ingestedAt == 't'
