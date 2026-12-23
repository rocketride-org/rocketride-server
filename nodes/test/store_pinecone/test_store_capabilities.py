# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""store_pinecone offers no purge and no listing, and says a write did not check the trash.

Pinecone is eventually consistent, which its stand-in here is not: a driver that opted in would pass on the
stand-in and give wrong answers on Pinecone. So the refusals themselves are pinned.
"""

import types


def test_the_tools_refuse_purge_and_listing_and_never_claim_a_checked_trash():
    """Purge and list_documents are refused, and a write over a trashed document answers trash_checked false."""
    from ai.common.store import VectorStoreToolMixin

    from .test_record_updates import _make_obj_vectors, _make_store

    trash = _make_obj_vectors('report', 2, is_deleted=True)
    store, index = _make_store(trash)
    store.createCollection = lambda chunks: True
    tools = VectorStoreToolMixin.__new__(VectorStoreToolMixin)
    tools.IGlobal = types.SimpleNamespace(serverName='pinecone')
    tools.settings = {}
    tools._store = lambda: store

    assert tools.purge({'object_ids': ['report']}) == {
        'success': False,
        'error': 'pinecone.purge is not available: this store does not purge the trash',
    }
    assert index.describe_index_stats()['total_vector_count'] == 2
    assert tools.list_documents({})['success'] is False

    document = {'object_id': 'report', 'content': 'new', 'metadata': {'chunkId': 5}}
    answer = tools.upsert({'documents': [{**document, 'embedding': [1.0, 0.0, 0.0], 'embedding_model': 'm'}]})
    assert (answer['success'], answer['trash_checked']) == (True, False)
    assert store.exact_object_match is False
