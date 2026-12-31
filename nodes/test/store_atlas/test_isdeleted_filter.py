# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Unit tests for Atlas MongoDB vector store _convertFilter and empty-list guards.

These tests validate the filter-building logic without requiring a MongoDB
connection. They mock pymongo to isolate the Store class's filter construction.

Usage:
    python -m pytest nodes/test/store_atlas/test_isdeleted_filter.py -v
"""

import importlib
import importlib.util
import re
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# Lightweight DocFilter stand-in
# ---------------------------------------------------------------------------


class DocFilter:
    """Minimal DocFilter matching the real schema for filter-building tests."""

    def __init__(self, **kwargs):
        """Build a filter instance from keyword fields."""
        self.nodeId = kwargs.get('nodeId', None)
        self.isTable = kwargs.get('isTable', None)
        self.tableIds = kwargs.get('tableIds', None)
        self.parent = kwargs.get('parent', None)
        self.parents = kwargs.get('parents', None)
        self.permissions = kwargs.get('permissions', None)
        self.objectIds = kwargs.get('objectIds', None)
        self.isDeleted = kwargs.get('isDeleted', None)
        self.chunkIds = kwargs.get('chunkIds', None)
        self.minChunkId = kwargs.get('minChunkId', None)
        self.maxChunkId = kwargs.get('maxChunkId', None)
        self.limit = kwargs.get('limit', 25)
        self.offset = kwargs.get('offset', 0)


# ---------------------------------------------------------------------------
# Load atlas.py directly by file path (bypasses atlas/__init__.py)
# ---------------------------------------------------------------------------

# pymongo is stubbed only while atlas.py runs: the module binds the names it uses
# at import, and the tests patch atlas_mod.OperationFailure. Afterwards sys.modules
# holds what it held before (the real pymongo or nothing).
# Do NOT stub pydantic: atlas.py imports ai.common.store -> rocketlib, and
# rocketlib.types needs the real pydantic (BaseModel, ConfigDict, Field).
_PYMONGO_MODULES = (
    'pymongo',
    'pymongo.collection',
    'pymongo.database',
    'pymongo.errors',
    'pymongo.operations',
)
_saved_modules = {name: sys.modules.get(name) for name in _PYMONGO_MODULES}
for _name in _PYMONGO_MODULES:
    sys.modules[_name] = MagicMock()
try:
    _atlas_path = Path(__file__).parent.parent.parent / 'src' / 'nodes' / 'store_atlas' / 'atlas.py'
    _spec = importlib.util.spec_from_file_location('_atlas_direct', _atlas_path)
    atlas_mod = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(atlas_mod)
finally:
    for _name, _module in _saved_modules.items():
        if _module is None:
            sys.modules.pop(_name, None)
        else:
            sys.modules[_name] = _module

Store = atlas_mod.Store


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def store():
    """Create a Store instance with all MongoDB calls mocked out."""
    # The resolved config: the keys the driver reads, flat
    config = {
        'database': 'testdb',
        'collection': 'testcol',
        'score': 0.5,
        'serverName': 'atlas',
    }

    # The caller's client, which the IGlobal builds once and hands to every store
    mock_client = MagicMock()
    mock_db = MagicMock()
    mock_collection = MagicMock()
    mock_client.__getitem__ = MagicMock(return_value=mock_db)
    mock_db.__getitem__ = MagicMock(return_value=mock_collection)

    s = Store('mongodb', config, {}, mock_client)
    s.collection = mock_collection
    s.database = mock_db
    s.doesCollectionExist = lambda *_a, **_kw: True
    yield s


# ============================================================================
# _convertFilter tests
# ============================================================================


class TestConvertFilterIsDeleted:
    """Verify _convertFilter correctly handles the isDeleted field."""

    def test_default_filter_excludes_deleted(self, store):
        """DocFilter() with no args should add meta.isDeleted=False."""
        f = DocFilter()
        result = store._convertFilter(f)
        assert 'meta.isDeleted' in result
        assert result['meta.isDeleted'] is False

    def test_explicit_false_excludes_deleted(self, store):
        """DocFilter(isDeleted=False) should add meta.isDeleted=False."""
        f = DocFilter(isDeleted=False)
        result = store._convertFilter(f)
        assert result['meta.isDeleted'] is False

    def test_explicit_true_includes_all(self, store):
        """DocFilter(isDeleted=True) should NOT add meta.isDeleted filter."""
        f = DocFilter(isDeleted=True)
        result = store._convertFilter(f)
        assert 'meta.isDeleted' not in result

    def test_combined_with_nodeId(self, store):
        """Combining isDeleted=False with nodeId should produce both keys."""
        f = DocFilter(nodeId='node-1', isDeleted=False)
        result = store._convertFilter(f)
        assert result['meta.nodeId'] == 'node-1'
        assert result['meta.isDeleted'] is False

    def test_combined_with_objectIds(self, store):
        """IsDeleted filter should coexist with objectIds."""
        f = DocFilter(objectIds=['obj-a', 'obj-b'])
        result = store._convertFilter(f)
        assert result['meta.objectId'] == {'$in': ['obj-a', 'obj-b']}
        assert result['meta.isDeleted'] is False

    def test_isdeleted_true_with_objectIds(self, store):
        """isDeleted=True + objectIds should only have objectIds filter."""
        f = DocFilter(objectIds=['schema'], isDeleted=True)
        result = store._convertFilter(f)
        assert result['meta.objectId'] == {'$in': ['schema']}
        assert 'meta.isDeleted' not in result

    def test_parent_matches_the_folder_exactly(self, store):
        """A parent is compared for equality in search and listing, never as a case-folded regex."""
        assert store._convertFilter(DocFilter(parent='/a(1)'))['meta.parent'] == '/a(1)'
        store.getPaths(parent='/a(1)')
        assert store.collection.find.call_args.args[0]['meta.parent'] == '/a(1)'

    def test_parents_keeps_only_the_listed_paths(self, store):
        """A parents list is an $in on meta.parent, narrowed to parent when both are set."""
        assert store._convertFilter(DocFilter(parents=['/a', '/b']))['meta.parent'] == {'$in': ['/a', '/b']}
        assert store._convertFilter(DocFilter(parent='/a', parents=['/a', '/b']))['meta.parent'] == {'$in': ['/a']}
        assert store._convertFilter(DocFilter(parent='/c', parents=['/a']))['meta.parent'] == {'$in': []}


# ============================================================================
# Empty-list guard tests
# ============================================================================


class TestEmptyListGuards:
    """Verify that mutation methods short-circuit on empty objectIds."""

    def test_remove_noop_on_empty_list(self, store):
        """remove([]) should return immediately without calling MongoDB."""
        store.remove([])
        store.collection.delete_many.assert_not_called()

    def test_markDeleted_noop_on_empty_list(self, store):
        """markDeleted([]) should return immediately without calling MongoDB."""
        store.markDeleted([])
        store.collection.update_many.assert_not_called()

    def test_markActive_noop_on_empty_list(self, store):
        """markActive([]) should return immediately without calling MongoDB."""
        store.markActive([])
        store.collection.update_many.assert_not_called()

    def test_remove_calls_mongodb_with_ids(self, store):
        """remove() with IDs should call delete_many."""
        store.remove(['id-1', 'id-2'])
        store.collection.delete_many.assert_called_once_with({'meta.objectId': {'$in': ['id-1', 'id-2']}})

    def test_markDeleted_calls_mongodb_with_ids(self, store):
        """markDeleted() with IDs should call update_many."""
        store.markDeleted(['id-1'])
        store.collection.update_many.assert_called_once_with(
            {'meta.objectId': {'$in': ['id-1']}},
            {'$set': {'meta.isDeleted': True}},
        )


# ============================================================================
# A failed semantic search
# ============================================================================


class _OperationFailure(Exception):
    """A real exception class standing in for pymongo's, which is mocked here."""


class TestSemanticSearchFailure:
    """A vector search MongoDB refuses reaches the caller as that error."""

    def test_a_failed_search_raises_its_own_error(self, store):
        """An OperationFailure is raised as itself, never an UnboundLocalError over unset results."""
        query = MagicMock(embedding=[0.1, 0.2], embedding_model='model')
        store.collection.aggregate.side_effect = _OperationFailure('index not ready')
        with patch.object(atlas_mod, 'OperationFailure', _OperationFailure):
            with pytest.raises(_OperationFailure, match='index not ready'):
                store.searchSemantic(query, DocFilter())

    def test_a_search_that_succeeds_returns_its_documents(self, store):
        """The raise is on the failure only: a search that answers goes through the conversion."""
        query = MagicMock(embedding=[0.1, 0.2], embedding_model='model')
        store.collection.aggregate.return_value = iter([])
        store._convertToDocs = MagicMock(return_value=['converted'])
        with patch.object(atlas_mod, 'OperationFailure', _OperationFailure):
            assert store.searchSemantic(query, DocFilter()) == ['converted']
        store._convertToDocs.assert_called_once_with([], include_score=True)

    def test_markActive_calls_mongodb_with_ids(self, store):
        """markActive() with IDs should call update_many."""
        store.markActive(['id-1'])
        store.collection.update_many.assert_called_once_with(
            {'meta.objectId': {'$in': ['id-1']}},
            {'$set': {'meta.isDeleted': False}},
        )


def test_trash_round_trip_filters_paths_before_paging(store):
    class Cursor(list):
        def skip(self, offset):
            return Cursor(self[offset:])

        def limit(self, limit):
            return Cursor(self[:limit])

    rows = [
        {'meta': {'objectId': oid, 'chunkId': chunk, 'parent': f'/{oid}', 'isDeleted': oid == 'schema'}}
        for oid, chunk in [('a', 0), ('a', 1), ('b', 0), ('schema', 0)]
    ]

    def find(query):
        def matches(row):
            for field, value in query.items():
                actual = row['meta'][field.removeprefix('meta.')]
                if isinstance(value, dict):
                    if not re.search(value['$regex'], actual, re.IGNORECASE):
                        return False
                elif actual != value:
                    return False
            return True

        return Cursor(row for row in rows if matches(row))

    def update_many(query, update):
        for row in rows:
            if row['meta']['objectId'] in query['meta.objectId']['$in']:
                row['meta']['isDeleted'] = update['$set']['meta.isDeleted']

    store.collection.find.side_effect = find
    store.collection.update_many.side_effect = update_many
    store.markDeleted(['a'])
    assert store.getPaths(limit=1) == {'/b': 'b'}
    assert store.getPaths(parent='/a') == {}
    assert store.getPaths(offset=1, limit=1) == {}
    store.markActive(['a'])
    assert store.getPaths(parent='/a') == {'/a': 'a'}
    assert store.getPaths() == {'/a': 'a', '/b': 'b'}


# ============================================================================
# Vector index tests
# ============================================================================


def test_the_vector_index_is_a_vector_search_index_with_every_filter_field(store, monkeypatch):
    """$vectorSearch reads only a vectorSearch index, and filters only on the fields it declares."""
    models = []
    monkeypatch.setattr(atlas_mod, 'SearchIndexModel', lambda **kwargs: models.append(kwargs) or kwargs)
    store._doesCollectionExist = lambda: True
    store.collection.list_search_indexes.return_value = []

    store._createCollection(vectorSize=5)

    (model,) = models
    assert (model['type'], model['name']) == ('vectorSearch', store.vector_index_name)
    fields = model['definition']['fields']
    assert {'type': 'vector', 'path': 'embedding', 'numDimensions': 5, 'similarity': store.similarity} in fields
    filtered = {field['path'] for field in fields if field['type'] == 'filter'}
    every = DocFilter(
        nodeId='n', isTable=False, tableIds=[0], parent='/', permissions=[0], objectIds=['o'], chunkIds=[0]
    )
    assert set(store._convertFilter(every)) <= filtered
    store.collection.create_search_index.assert_called_once_with(model)
