# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""list_documents, purge and the trash report of store_atlas.

Every test runs on a small stand-in collection that applies the driver's own filters and pipelines, and
once more on a real MongoDB when RR_TEST_MONGO_URI names one, for example mongodb://127.0.0.1:27017; CI
starts none. Community MongoDB has everything used here (only the vector index is Atlas's own). Each test
has its own collection, dropped afterwards.
"""

import copy
import importlib.util
import os
import sys
import types
from pathlib import Path
from uuid import uuid4

import pytest

_NODE_DIR = Path(__file__).resolve().parents[2] / 'src/nodes/store_atlas'
_URI = os.environ.get('RR_TEST_MONGO_URI')


class _Cursor(list):
    """The result of a find, cut by ``limit``."""

    def limit(self, count):
        """Keep the first documents."""
        return _Cursor(self[:count])


class _Collection:
    """A MongoDB collection for the operators the driver uses; anything else fails the test."""

    def __init__(self):
        """Start without a document."""
        self.rows = {}
        self.ignores_case = False  # the collection's default collation, which a request without one gets

    @staticmethod
    def _value(row, path):
        """Follow a dotted path into a document."""
        for part in path.split('.'):
            row = row.get(part) if isinstance(row, dict) else None
        return row

    def _find(self, chunks, collation=None):
        """Return the documents a filter of equality, $in and $ne clauses matches."""
        assert collation in (None, {'locale': 'simple'})
        fold = self.ignores_case and collation is None

        def key(value):
            """Return what the collation compares."""
            return value.casefold() if fold and isinstance(value, str) else value

        tests = {
            '$in': lambda value, wanted: key(value) in [key(item) for item in wanted],
            '$ne': lambda value, wanted: key(value) != key(wanted),
        }
        found = []
        for row in self.rows.values():
            for path, clause in chunks.items():
                clause = clause if isinstance(clause, dict) else {'$in': [clause]}
                if not all(tests[name](self._value(row, path), wanted) for name, wanted in clause.items()):
                    break
            else:
                found.append(row)
        return found

    def bulk_write(self, requests):
        """Replace or insert each document under its _id."""
        for request in requests:
            self.rows[request._doc['_id']] = copy.deepcopy(request._doc)

    def update_many(self, chunks, update):
        """Set fields one level under a key."""
        for row in self._find(chunks):
            for path, value in update['$set'].items():
                parent, field = path.split('.')
                row[parent][field] = value

    def delete_many(self, chunks, collation=None):
        """Delete what the filter matches."""
        for row in self._find(chunks, collation):
            del self.rows[row['_id']]

    def find(self, chunks):
        """Return the documents the filter matches."""
        return _Cursor(self._find(chunks))

    def count_documents(self, chunks):
        """Count the documents the filter matches."""
        return len(self._find(chunks))

    def distinct(self, path, chunks, collation):
        """Return the distinct values, in no useful order."""
        assert collation == {'locale': 'simple'}
        return list({self._value(row, path) for row in self._find(chunks, collation)})

    def aggregate(self, pipeline, collation):
        """Run $match, $group, $sort by _id, $skip, $limit and $count."""
        assert collation == {'locale': 'simple'}
        match, group, *stages = pipeline
        assert group['$group'] == {
            '_id': '$meta.objectId',
            'parent': {'$min': '$meta.parent'},
            'chunk_count': {'$sum': 1},
            'ingested_at': {'$max': {'$cond': [{'$eq': ['$meta.chunkId', 0]}, '$meta.ingestedAt', None]}},
        }
        groups = {}
        for row in self._find(match['$match'], collation):
            meta = row['meta']
            empty = {'_id': meta['objectId'], 'parent': None, 'chunk_count': 0, 'ingested_at': None}
            entry = groups.setdefault(meta['objectId'], empty)
            entry['chunk_count'] += 1
            if meta['chunkId'] == 0 and meta.get('ingestedAt'):
                entry['ingested_at'] = max(entry['ingested_at'] or '', meta['ingestedAt'])
            entry['parent'] = min(filter(None, (entry['parent'], meta['parent'])), default=None)
        rows = list(reversed(groups.values()))
        for stage in stages:
            [(name, argument)] = stage.items()
            if name == '$sort':
                assert argument == {'_id': 1}
                rows.sort(key=lambda entry: entry['_id'])
            elif name == '$count':
                rows = [{argument: len(rows)}] if rows else []
            else:
                rows = {'$skip': rows[argument:], '$limit': rows[:argument]}[name]
        return iter(rows)


class _Database(dict):
    """A MongoDB database: a collection is made when named and exists once it holds a document."""

    def __missing__(self, name):
        """Make the collection."""
        self[name] = _Collection()
        return self[name]

    def list_collection_names(self):
        """Name the collections that exist."""
        return [name for name, collection in self.items() if collection.rows]


@pytest.fixture(params=['stand-in', 'server'])
def store(request, monkeypatch):
    """The driver on a collection that does not exist until ``_write`` stores something."""
    if request.param == 'server' and not _URI:
        pytest.skip('Set RR_TEST_MONGO_URI to a MongoDB test server; CI starts none')
    pymongo = pytest.importorskip('pymongo')
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=lambda *args, **kwargs: None))
    spec = importlib.util.spec_from_file_location('atlas_list_under_test', _NODE_DIR / 'atlas.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    name = 'c' + uuid4().hex
    if request.param == 'server':
        client = pymongo.MongoClient(_URI)
    else:
        client = {'rr_test': _Database()}
    driver = module.Store('atlas', {'database': 'rr_test', 'collection': name, 'score': 0.0}, {}, client)
    yield driver
    if request.param == 'server':
        client['rr_test'].drop_collection(name)
        client.close()


def _docs(object_id, chunk_ids, parent='/p', deleted=False):
    """Build one embedded chunk per chunk ID."""
    from ai.common.schema import Doc, DocMetadata

    return [
        Doc(
            page_content='text',
            metadata=DocMetadata(objectId=object_id, chunkId=chunk_id, parent=parent, isDeleted=deleted),
            embedding=[1.0, 0.0],
            embedding_model='test-model',
        )
        for chunk_id in chunk_ids
    ]


def _write(store, chunks, **options):
    """Write chunks without the collection setup, which needs Atlas for its vector index."""
    return store.addChunks(chunks, checkCollection=False, **options)


def _row(object_id, chunk_count, parent='/p'):
    """Build one row of a listing."""
    return {'object_id': object_id, 'parent': parent, 'chunk_count': chunk_count}


def _untimed(rows):
    """Drop the ingestion times, which test_store_ingestion_time.py checks."""
    return [{key: value for key, value in row.items() if key != 'ingested_at'} for row in rows]


def test_a_missing_collection_is_empty_and_not_an_error(store):
    """Before the first write there is nothing to list or purge."""
    assert store.listDocuments() == []
    assert store.countDocuments() == 0
    assert store.removeTrashed(['a']) == []


def test_listing_has_one_row_per_document_in_object_id_order(store):
    """Every document appears once with its own parent and count; the control row is in neither list."""
    _write(store, _docs('schema', [0], deleted=True))
    _write(store, _docs('c', [0], parent='/other') + _docs('a', [0]) + _docs('b', range(3)) + _docs('B', [0]))
    assert _untimed(store.listDocuments()) == [_row('B', 1), _row('a', 1), _row('b', 3), _row('c', 1, '/other')]
    assert store.countDocuments() == 4
    assert store.listDocuments(deleted=True) == []
    assert store.countDocuments(deleted=True) == 0


def test_pages_follow_each_other_without_a_gap(store):
    """Pages are cut from one order, and a page past the end is empty."""
    ids = [f'doc-{number:02}' for number in range(25)]
    _write(store, [chunk for object_id in reversed(ids) for chunk in _docs(object_id, [0])])
    pages = [_untimed(store.listDocuments(offset=offset, limit=10)) for offset in (0, 10, 20, 30)]
    assert [len(page) for page in pages] == [10, 10, 5, 0]
    assert [row for page in pages for row in page] == [_row(object_id, 1) for object_id in ids]


def test_the_parent_filter_is_the_exact_path(store):
    """A path that differs by case, a prefix or a pattern character is not listed."""
    _write(
        store,
        _docs('a', [0], parent='/x.y')
        + _docs('b', [0], parent='/x')
        + _docs('c', [0], parent='/X')
        + _docs('d', [0], parent='/x-y'),
    )
    assert _untimed(store.listDocuments(parent='/x')) == [_row('b', 1, '/x')]
    assert _untimed(store.listDocuments(parent='/x.y')) == [_row('a', 1, '/x.y')]
    assert store.countDocuments(parent='/x') == 1


def test_a_document_lists_in_each_state_with_the_chunks_it_has_there(store):
    """A document written again without its chunk 0 is live and in the trash, each with its own count."""
    _write(store, _docs('a', [0, 1], deleted=True) + _docs('b', [0]))
    _write(store, _docs('a', [5]))
    assert _untimed(store.listDocuments(deleted=True)) == [_row('a', 2)]
    assert store.countDocuments(deleted=True) == 1
    assert _untimed(store.listDocuments()) == [_row('a', 1), _row('b', 1)]


def test_purge_removes_only_trashed_chunks_of_exactly_the_given_objects(store):
    """A live chunk stays, also beside trashed chunks of its own object, and so does a lookalike's trash."""
    for object_id in ('gone', 'gone ', 'Gone', 'g.ne', 'half'):
        _write(store, _docs(object_id, range(1, 4), deleted=True))
    _write(store, _docs('half', [9]) + _docs('live', [0]))

    assert store.removeTrashed(['live', 'gone', 'half', 'never']) == ['live', 'half']
    assert _untimed(store.listDocuments(deleted=True)) == [_row('Gone', 3), _row('g.ne', 3), _row('gone ', 3)]
    assert _untimed(store.listDocuments()) == [_row('half', 1), _row('live', 1)]


def test_a_write_names_its_objects_that_were_in_the_trash(store):
    """Only the batch's own trashed objects are named, in batch order; an empty list says nothing was."""
    trash = _docs('a', range(3), deleted=True) + _docs('b', [0], deleted=True) + _docs('b ', [0], deleted=True)
    assert _write(store, trash + _docs('live', [0]), reportTrash=True) == []
    assert _write(store, _docs('live', [1]) + _docs('b', [0]) + _docs('a', [0]), reportTrash=True) == ['b', 'a']
    assert _untimed(store.listDocuments()) == [_row('a', 1), _row('b', 1), _row('live', 2)]


def test_a_data_lane_write_does_not_read_the_trash(store, monkeypatch):
    """The lane has no use for the answer, so it does not pay the request."""
    _write(store, _docs('a', [0], deleted=True))
    reads = []
    monkeypatch.setattr(store, '_storedObjects', lambda *args, **conditions: reads.append(args) or [])
    assert _write(store, _docs('a', [0])) is None
    assert reads == []


def test_a_failed_trash_read_does_not_fail_the_write(store, monkeypatch):
    """The report is lost (None: not checked), the chunk is written."""

    def refuse(*_args, **_kwargs):
        """Fail like a client whose server refused the read."""
        raise RuntimeError('distinct refused')

    with monkeypatch.context() as patch:
        patch.setattr(store, '_storedObjects', refuse)
        assert _write(store, _docs('a', [0]), reportTrash=True) is None
    assert store.countDocuments() == 1


def test_a_collections_own_collation_does_not_loosen_the_match(store):
    """A collection its owner created case-insensitive still lists and purges by the exact ID."""
    if isinstance(store.collection, _Collection):
        store.collection.ignores_case = True
    else:
        store.database.create_collection(store.collection_name, collation={'locale': 'en', 'strength': 1})
    _write(store, _docs('a', [1], deleted=True) + _docs('A', [1], deleted=True))
    assert _untimed(store.listDocuments(deleted=True)) == [_row('A', 1), _row('a', 1)]
    assert _write(store, _docs('A', [2]), reportTrash=True) == ['A']
    assert store.removeTrashed(['a']) == []
    assert _untimed(store.listDocuments(deleted=True)) == [_row('A', 1)]


def test_the_driver_offers_listing_and_purge(store):
    """The tools read these flags to offer list_documents and purge."""
    assert store.supports_document_listing is True
    assert store.exact_object_match is True
    assert store.supports_purge is True


class _SetupRecordUnreadable(Exception):
    """What the test below did after its first write was refused."""


@pytest.mark.xfail(
    strict=True,
    raises=_SetupRecordUnreadable,
    reason='The setup record is stored with its empty fields, which reading it back refuses; #3033 fixes that',
)
def test_a_collection_the_node_created_takes_a_second_write_and_a_soft_delete(store):
    """The tools' own path, which checks the setup record: write, trash, write again, count."""
    store._createCollection = lambda size: True  # its indexes need Atlas
    assert store.addChunks(_docs('a', [0]), reportTrash=True) == []
    try:
        store.markDeleted(['a'])
        reported = store.addChunks(_docs('a', [0]), reportTrash=True)
        counted = store.count_documents()
    except Exception as exc:
        raise _SetupRecordUnreadable from exc
    assert (reported, counted) == (['a'], 2)


def test_a_listing_shows_when_each_document_was_started(store):
    """The time of chunk 0 in the listed state; a document without one, or from before, has no such key."""
    times = iter(['t1', 't2', 't3'])
    store.ingestionTime = lambda: next(times)
    _write(store, _docs('a', [0, 1]) + _docs('no-first', [4]) + _docs('old', [0]))
    _write(store, _docs('a', [2]))  # a later batch of the same document
    store.collection.update_many({'meta.objectId': {'$in': ['old']}}, {'$set': {'meta.ingestedAt': None}})
    assert store.listDocuments() == [{**_row('a', 3), 'ingested_at': 't1'}, _row('no-first', 1), _row('old', 1)]

    store.doesCollectionExist = lambda: True  # the setup record this node cannot read back
    store.markDeleted(['a'])
    assert store.listDocuments(deleted=True) == [{**_row('a', 3), 'ingested_at': 't1'}]
    _write(store, _docs('a', [0]))  # written again from its first chunk
    assert store.listDocuments()[0] == {**_row('a', 1), 'ingested_at': 't3'}
