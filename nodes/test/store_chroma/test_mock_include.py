# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The chromadb mock follows the client's include rules (#3353).

Chroma returns None for a field that ``include`` leaves out. The mock returned
an empty list instead, so a store that read a field it never asked for still
passed against the mock while it failed against a real server.
"""

from __future__ import annotations

import uuid

import pytest

# The shared mock, imported as part of this test package: the real
# chromadb package, if loaded, is left alone
from ..mocks import chromadb as chroma_mock


@pytest.fixture
def collection():
    """A mock collection of its own, holding two records, removed afterwards."""
    name = f'test-mock-include-{uuid.uuid4().hex}'
    coll = chroma_mock.MockCollection(name)
    coll.add(
        ids=['a', 'b'],
        embeddings=[[0.1], [0.2]],
        metadatas=[{'chunkId': 0}, {'chunkId': 1}],
        documents=['first', 'second'],
    )
    yield coll
    chroma_mock.MockCollection._all_storage.pop(name, None)


@pytest.mark.parametrize(
    'include, left_out',
    [
        (['metadatas'], ('documents', 'embeddings')),
        (['documents'], ('metadatas', 'embeddings')),
        (['metadatas', 'documents'], ('embeddings',)),
    ],
)
def test_a_field_the_request_did_not_include_comes_back_as_none(collection, include, left_out):
    results = collection.get(include=include)

    assert results['ids'] == ['a', 'b']
    for name in left_out:
        assert results[name] is None
    for name in include:
        assert len(results[name]) == 2


def test_with_no_include_metadatas_and_documents_come_back(collection):
    results = collection.get()

    assert results['documents'] == ['first', 'second']
    assert len(results['metadatas']) == 2
    assert results['embeddings'] is None
