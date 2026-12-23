# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Real Chroma tests for the store_chroma driver.

Run with the built engine and RR_TEST_CHROMA_URL set to a Chroma server's address, for example
http://127.0.0.1:8000. Without the variable every test skips; CI starts no Chroma. Each test writes
to its own collection and drops it afterwards. The driver and the chromadb client are real.
"""

import importlib.util
import os
import sys
import types
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import pytest

_NODE_DIR = Path(__file__).resolve().parents[2] / 'src/nodes/store_chroma'
_URL = os.environ.get('RR_TEST_CHROMA_URL')

pytestmark = pytest.mark.skipif(not _URL, reason='Set RR_TEST_CHROMA_URL to a Chroma test server; CI starts none')


@pytest.fixture
def store(monkeypatch):
    """The driver on a new collection of the test server, dropped afterwards."""
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=lambda *args, **kwargs: None))
    spec = importlib.util.spec_from_file_location('chroma_live_under_test', _NODE_DIR / 'chroma.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    url = urlsplit(_URL)
    client = module.chromadb.HttpClient(host=url.hostname, port=url.port or 8000)
    name = 'rr_test_' + uuid4().hex
    yield module.Store('chroma', {'collection': name, 'score': 0.0}, {}, client)
    client.delete_collection(name)


def _doc(object_id, chunk_id=0):
    """Build an embedded live chunk."""
    from ai.common.schema import Doc, DocMetadata

    return Doc(
        page_content=f'{chunk_id}',
        metadata=DocMetadata(objectId=object_id, chunkId=chunk_id, parent='/p', isDeleted=False),
        embedding=[1.0, 0.0, 0.0],
        embedding_model='test-model',
    )


@pytest.mark.parametrize('object_id', ['x', 'x ', "it's", 'a\\b', 'x\ny', '\u00e9', '1', '%'])
def test_a_write_names_exactly_the_object_that_was_in_the_trash(store, object_id):
    """The object ID written again is reported from the trash; IDs that only resemble it are not."""
    from ai.common.schema import DocFilter

    lookalikes = [other for other in ('x', 'X', ' x', 'x y', 'e', '11', 'its') if other != object_id]
    store.addChunks([_doc(object_id, chunk_id) for chunk_id in range(3)] + [_doc(other) for other in lookalikes])
    store.markDeleted([object_id])

    # Without chunk 0 the stored chunks stay, so the lookalikes are asked for while the trash still holds the object
    assert store.addChunks([_doc(other, 1) for other in lookalikes], reportTrash=True) == []
    assert store.addChunks([_doc(object_id, 7)] + [_doc(other, 2) for other in lookalikes], reportTrash=True) == [
        object_id
    ]
    live = store.get(DocFilter(objectIds=[object_id]))
    assert [(doc.metadata.objectId, doc.metadata.chunkId) for doc in live] == [(object_id, 7)]


def test_the_time_of_a_chunk_is_read_back_and_survives_the_trash(store):
    """Each batch keeps its own time through soft-delete and restore; a chunk of an older node has none."""
    from ai.common.schema import DocFilter

    times = iter(['control', 't1', 't2'])
    store.ingestionTime = lambda: next(times)
    store.addChunks([_doc('a', 0), _doc('a', 1)])
    store.addChunks([_doc('a', 2)])
    # What this node wrote before it recorded the time
    store.ingestionTime = lambda: None
    store.storedMetadata = lambda metadata, ingestedAt: metadata
    store.addChunks([_doc('a', 3)])

    def held():
        """Return the time read back with each chunk ID."""
        docs = store.get(DocFilter(objectIds=['a']))
        return {doc.metadata.chunkId: getattr(doc.metadata, 'ingestedAt', None) for doc in docs}

    assert held() == {0: 't1', 1: 't1', 2: 't2', 3: None}
    store.markDeleted(['a'])
    assert held() == {}
    store.markActive(['a'])
    assert held() == {0: 't1', 1: 't1', 2: 't2', 3: None}
