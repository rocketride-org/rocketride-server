# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Purge and the trash report of store_astra, on astrapy's real SDK with only HTTP replaced.

The Data API here is a small stand-in that applies a command's own filter to stored documents, refuses
what the real one refuses (more than 100 values in one ``$in``) and deletes at most 20 documents per
request, as the real one does. It cannot show the server's own per-document check of the filter.
"""

import threading
from unittest.mock import Mock

import pytest

from ai.common.schema import Doc, DocMetadata

# The same SDK collection and driver as the other Astra tests, with its HTTP requests in a Mock
from .test_active_paths import astra  # noqa: F401


class _DataApi:
    """Answers the commands the driver sends from a dict of documents, and logs their names."""

    def __init__(self):
        """Start with no document."""
        self.documents = {}
        self.commands = []
        self.fail_find = False

    def _matching(self, clauses):
        """Return the IDs of the documents every clause of the filter matches, compared as Astra does."""

        def value(document, path):
            """Follow a dotted path into the document."""
            for part in path.split('.'):
                document = document.get(part) if isinstance(document, dict) else None
            return document

        def matches(document, path, wanted):
            """Test one clause: equality, or $in."""
            if not isinstance(wanted, dict):
                return value(document, path) == wanted
            [(operator, values)] = wanted.items()
            assert operator == '$in' and len(values) <= 100, 'the Data API refuses this filter'
            return value(document, path) in values

        assert clauses, 'an empty filter matches the whole collection'
        return [
            key
            for key, document in self.documents.items()
            if all(matches(document, path, wanted) for path, wanted in clauses.items())
        ]

    def request(self, payload, **_kwargs):
        """Answer one HTTP request."""
        [(command, body)] = payload.items()
        self.commands.append(command)
        if command == 'insertMany':
            self.documents.update({document['_id']: document for document in body['documents']})
            return {'status': {'insertedIds': [document['_id'] for document in body['documents']]}}
        if command == 'findOneAndReplace':
            [key] = self._matching(body['filter'])
            self.documents[key] = {**body['replacement'], '_id': key}
            return {'data': {'document': {'_id': key}}, 'status': {'matchedCount': 1, 'modifiedCount': 1}}
        keys = self._matching(body['filter'])
        if command == 'deleteMany':
            for key in keys[:20]:
                del self.documents[key]
            return {'status': {'deletedCount': len(keys[:20]), **({'moreData': True} if len(keys) > 20 else {})}}
        if command == 'updateMany':
            for key in keys:
                self.documents[key]['meta']['isDeleted'] = body['update']['$set']['meta.isDeleted']
            return {'status': {'matchedCount': len(keys), 'modifiedCount': len(keys)}}
        assert command == 'find'
        if self.fail_find and '_id' not in body['filter']:
            raise RuntimeError('find refused')
        keys = keys[: min(20, body.get('options', {}).get('limit', 20))]
        return {'data': {'documents': [self.documents[key] for key in keys], 'nextPageState': None}}


@pytest.fixture
def store(astra):  # noqa: F811
    """The driver on an empty stand-in Data API, as ``(store, api)``."""
    driver, request = astra
    api = _DataApi()
    request.side_effect = api.request
    driver.createCollection = Mock(return_value=True)
    return driver, api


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


def _held(api):
    """Return the (objectId, isDeleted) of every stored document, sorted."""
    return sorted((doc['meta']['objectId'], doc['meta']['isDeleted']) for doc in api.documents.values())


def test_purge_removes_only_trashed_chunks_of_exactly_the_given_objects(store):
    """A live chunk stays, also beside trashed chunks of its own object, and so does a lookalike's trash."""
    driver, api = store
    for object_id in ('gone', 'gone ', 'Gone', 'half'):
        driver.addChunks(_chunks(object_id, range(1, 46), deleted=True))
    driver.addChunks(_chunks('half', [99]) + _chunks('live', [1]))

    assert driver.removeTrashed(['live', 'gone', 'half', 'never']) == ['live', 'half']
    assert _held(api) == [('Gone', True)] * 45 + [('gone ', True)] * 45 + [('half', False), ('live', False)]


def test_purge_splits_a_long_list_into_filters_the_data_api_takes(store):
    """Every ID of a list past the $in limit is purged, and every one that stayed is reported."""
    driver, api = store
    ids = [f'doc-{number:03}' for number in range(201)]
    for object_id in ids:
        driver.addChunks(_chunks(object_id, [1], deleted=True))
    driver.addChunks(_chunks(ids[0], [2]) + _chunks(ids[-1], [2]))

    assert driver.removeTrashed(ids) == [ids[0], ids[-1]]
    assert _held(api) == [(ids[0], False), (ids[-1], False)]


@pytest.mark.parametrize('count', [100, 101, 201])
def test_every_call_on_a_list_of_objects_splits_it_into_filters_the_data_api_takes(store, count):
    """delete, soft_delete and restore reach every ID of a list past the $in limit, and no other object."""
    driver, api = store
    ids = [f'doc-{number:03}' for number in range(count)]
    driver.addChunks([chunk for object_id in [*ids, 'other'] for chunk in _chunks(object_id, [1])])

    driver.markDeleted(ids)
    assert _held(api) == [(object_id, True) for object_id in ids] + [('other', False)]
    driver.markActive(ids)
    assert _held(api) == [(object_id, False) for object_id in [*ids, 'other']]
    driver.remove(ids)
    assert _held(api) == [('other', False)]


def test_purge_of_a_missing_collection_sends_nothing(store):
    """No collection means no trash."""
    driver, api = store
    driver._doesCollectionExist = lambda: False
    assert driver.removeTrashed(['a']) == []
    assert api.commands == []


def test_a_write_names_its_objects_that_were_in_the_trash(store):
    """Only the batch's own trashed objects are named, in batch order; asking adds one read, a data lane none."""
    driver, api = store
    # More trashed chunks than a page holds, so 'b' is found only by asking again without 'a'
    driver.addChunks(_chunks('a', range(30), deleted=True) + _chunks('b', [0], deleted=True))
    driver.addChunks(_chunks('b ', [0], deleted=True) + _chunks('live', [0]))
    assert driver.addChunks(_chunks('live', [1]) + _chunks('b', [0]) + _chunks('a', [0]), reportTrash=True) == [
        'b',
        'a',
    ]
    assert [row for row in _held(api) if not row[1]] == [('a', False), ('b', False), ('live', False), ('live', False)]

    api.commands.clear()
    assert driver.addChunks(_chunks('new', [1]), reportTrash=True) == []
    assert api.commands == ['find', 'find', 'insertMany']  # the trash, the chunks already stored, the write

    driver.markDeleted(['new'])
    api.commands.clear()
    assert driver.addChunks(_chunks('new', [2])) is None
    assert api.commands == ['find', 'insertMany']


def test_a_write_larger_than_one_filter_checks_every_object(store):
    """A batch of more objects than one $in takes is asked for in parts."""
    driver, _api = store
    driver.addChunks(_chunks('doc-150', [1], deleted=True))
    batch = [chunk for number in range(151) for chunk in _chunks(f'doc-{number}', [2])]
    assert driver.addChunks(batch, reportTrash=True) == ['doc-150']


def test_a_failed_trash_read_does_not_fail_the_write(store):
    """The report is lost (None: not checked), the chunk is written."""
    driver, api = store
    api.fail_find = True
    assert driver.addChunks(_chunks('a', [1]), reportTrash=True) is None
    assert _held(api) == [('a', False)]


def test_the_driver_offers_purge_and_no_listing(store):
    """The tools read these flags to offer purge and refuse list_documents."""
    driver, _api = store
    assert driver.exact_object_match is True
    assert driver.supports_purge is True
    assert driver.supports_document_listing is False


class _ControlRowUnreadable(Exception):
    """The second write of the test below was refused."""


@pytest.mark.xfail(
    strict=True,
    raises=_ControlRowUnreadable,
    reason='The driver drops the setup record it writes, so a collection takes one checked write (#4175); #4395 fixes that',
)
def test_a_second_checked_write_reports_the_trash_too(store):
    """The upsert tool's own path: the collection the first write made is checked before the second."""
    driver, _api = store
    del driver.createCollection
    driver.collectionLock = threading.Lock()
    made = []
    driver._doesCollectionExist = lambda: bool(made)
    driver._createCollection = lambda size: made.append(size) or True
    chunks = _chunks('a', [0])
    chunks[0].embedding_model = 'test-model'
    assert driver.addChunks(chunks, reportTrash=True) == []
    driver.markDeleted(['a'])
    try:
        reported = driver.addChunks(chunks, reportTrash=True)
    except Exception as exc:
        raise _ControlRowUnreadable from exc
    assert reported == ['a']
