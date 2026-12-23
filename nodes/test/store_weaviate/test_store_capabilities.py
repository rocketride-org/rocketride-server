# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""store_weaviate offers no purge and no listing, and says a write did not check the trash.

Its collections index ``objectId`` as word-tokenized text, so a filter on one ID also matches others. A
purge built on that filter would remove other documents, so the driver must not opt in while it holds.
"""

import sys
import types

from ai.common.store import VectorStoreToolMixin


def test_the_driver_does_not_claim_what_a_word_match_cannot_give(monkeypatch):
    """While ``objectId`` has the default tokenization, purge is refused before the driver is called."""
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=lambda *args, **kwargs: None))
    from .test_create_collection_index import _load_module

    module = _load_module()
    store = module.Store.__new__(module.Store)
    store.similarity = module.VectorDistances.COSINE
    created = {}

    def create(**kwargs):
        """Record how the collection is created."""
        created.update(kwargs)

    store.collection = 'Documents'
    store.client = types.SimpleNamespace(collections=types.SimpleNamespace(create=create))
    store._createCollection(2)
    [object_id] = [item for item in created['properties'] if item.name == 'objectId']
    assert getattr(object_id, 'tokenization', None) is None  # None: the server's default, by word

    instance = VectorStoreToolMixin.__new__(VectorStoreToolMixin)
    instance.IGlobal = types.SimpleNamespace(serverName='weaviate')
    instance.settings = {}
    instance._store = lambda: store
    removed = []
    store.removeTrashed = removed.append
    assert instance.purge({'object_ids': ['report']}) == {
        'success': False,
        'error': 'weaviate.purge is not available: this store does not purge the trash',
    }
    assert removed == []
    assert instance.list_documents({})['success'] is False
    assert store.exact_object_match is False
