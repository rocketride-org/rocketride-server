# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Unit tests for Atlas MongoDB vector store _convertFilter, remove and trash.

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
from unittest.mock import MagicMock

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
        'host': 'mongodb://localhost:27017',
        'score': 0.5,
        'serverName': 'atlas',
    }

    # The caller's client, which the IGlobal builds once and hands to every store
    mock_client = MagicMock()
    mock_db = MagicMock()
    mock_collection = MagicMock()
    mock_client.__getitem__ = MagicMock(return_value=mock_db)
    mock_db.__getitem__ = MagicMock(return_value=mock_collection)

    s = Store('mongodb+srv', config, {}, mock_client)
    s.collection = mock_collection
    s.database = mock_db
    s.doesCollectionExist = lambda *_a, **_kw: True
    yield s


# ============================================================================
# _convertFilter tests
# ============================================================================


class TestConvertFilterIsDeleted:
    """Verify _convertFilter correctly handles the isDeleted field."""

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


# ============================================================================
# Removing and trashing
# ============================================================================


class TestEmptyListGuards:
    """The mutation methods' queries."""

    def test_remove_calls_mongodb_with_ids(self, store):
        """remove() with IDs should call delete_many."""
        store.remove(['id-1', 'id-2'])
        store.collection.delete_many.assert_called_once_with({'meta.objectId': {'$in': ['id-1', 'id-2']}})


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
    assert store.getPaths(parent='/A') == {'/a': 'a'}
    assert store.getPaths() == {'/a': 'a', '/b': 'b'}
