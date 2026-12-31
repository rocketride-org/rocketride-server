# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Exercise Astra's real SDK signatures and cursors with only HTTP mocked.

Runs on whichever astrapy ``depends()`` resolves for the engine, the version the
store node itself gets at runtime, so an SDK change fails here before it reaches a
pipeline; no Astra account is needed.
Protocol mocks deliberately cannot substitute for the SDK in these regressions.
"""

import threading
from unittest.mock import Mock

import pytest
from astrapy import DataAPIClient
from astrapy.exceptions import TooManyDocumentsToCountException

from ai.common.schema import Doc, DocMetadata
from ai.common.store import CONTROL_OBJECT_ID
from nodes.store_astra.astra_db import Store, _count_floor


@pytest.fixture
def astra(monkeypatch):
    collection = (
        DataAPIClient('test-token')
        .get_database('https://00000000-0000-0000-0000-000000000000-us-east1.apps.astra.datastax.com')
        .get_collection('docs')
    )
    request = Mock()
    monkeypatch.setattr(collection._api_commander, 'request', request)
    store = Store.__new__(Store)
    store.collection_name = 'docs'
    store._doesCollectionExist = lambda: True
    # The store keeps its collection's handle, built once when it opens
    store.collection = collection
    return store, request


def page(documents, next_page=None):
    return {'data': {'documents': documents, 'nextPageState': next_page}}


def header(parent, object_id):
    return {'meta': {'parent': parent, 'objectId': object_id}}


@pytest.mark.parametrize('parent', [None, '/documents', '/literal.*"path'])
def test_paths_follow_sdk_pages_and_group_before_offset(astra, parent):
    store, request = astra
    request.side_effect = [
        page([header('/z', 'last'), header('/b', 'z-doc'), header('/a', 'first')], 'page-two'),
        page([header('/b', 'a-doc'), header('/c', 'third')]),
    ]
    assert store.getPaths(parent=parent, offset=1, limit=2) == {'/b': 'a-doc', '/c': 'third'}
    expected_filter = {'meta.chunkId': 0, 'meta.isDeleted': False}
    if parent is not None:
        expected_filter['meta.parent'] = parent
    assert request.call_count == 2
    for index, call in enumerate(request.call_args_list):
        payload = call.kwargs['payload']['find']
        assert payload['filter'] == expected_filter
        assert payload['projection'] == {'meta.parent': True, 'meta.objectId': True, '_id': False}
        assert 'sort' not in payload
        assert payload['options'] == ({} if index == 0 else {'pageState': 'page-two'})


@pytest.mark.parametrize('reverse', [False, True])
def test_paths_are_stable_and_exclude_invalid_headers_and_control_row(astra, reverse):
    store, request = astra
    rows = [
        header('/b', 'z'),
        header('/b', 'a'),
        header('/a', 'doc'),
        header('/internal', 'schema'),
        header('', 'doc'),
        header(None, 'doc'),
        header('/bad', None),
        header('/bad', 7),
        {'meta': None},
        {'meta': 'bad'},
        {},
    ]
    request.return_value = page(list(reversed(rows)) if reverse else rows)
    assert list(store.getPaths().items()) == [('/a', 'doc'), ('/b', 'a')]
    assert store.getPaths(offset=2) == {}


def test_absent_collection_does_not_request_data(astra):
    store, request = astra
    store._doesCollectionExist = lambda: False
    assert store.getPaths() == {}
    assert store.count_documents() == 0
    request.assert_not_called()


def test_count_uses_sdk_required_bound_and_counts_all_rows(astra):
    store, request = astra
    request.return_value = {'status': {'count': 42}}
    assert store.count_documents() == 42
    assert request.call_count == 1
    assert request.call_args.kwargs['payload'] == {'countDocuments': {'filter': {}}}


@pytest.mark.parametrize(
    'status, floor',
    [
        ({'count': 10001}, 10001),
        ({'count': 1000, 'moreData': True}, 1001),
        ({'count': 500, 'moreData': True}, 501),
        ({'count': 20000, 'moreData': True}, 20001),
    ],
    ids=['node-bound', 'server-default-limit', 'server-limit-below-default', 'server-limit-above-node-bound'],
)
@pytest.mark.parametrize('estimate', [123456, 5])
def test_count_past_the_ceiling_reports_the_server_estimate_but_never_below_it(astra, status, floor, estimate):
    """Above the node's bound or the server's limit, one estimate call replaces a scan of every row ID.

    The estimate can lag recent writes; the count is known to exceed the ceiling that fired.
    """
    store, request = astra
    request.side_effect = [{'status': status}, {'status': {'count': estimate}}]
    assert store.count_documents() == max(estimate, floor)
    assert request.call_count == 2
    assert request.call_args.kwargs['payload'] == {'estimatedDocumentCount': {}}


def test_count_floor_takes_the_data_api_default_when_the_refusal_names_no_limit():
    assert _count_floor(TooManyDocumentsToCountException('refused', server_max_count_exceeded=True)) == 1000
    assert _count_floor(TooManyDocumentsToCountException('refused', server_max_count_exceeded=False)) == 10000


@pytest.mark.parametrize('operation', ['getPaths', 'count_documents'])
def test_service_errors_are_not_reported_as_empty_results(astra, operation):
    store, request = astra
    request.side_effect = RuntimeError('service unavailable')
    with pytest.raises(RuntimeError, match='service unavailable'):
        getattr(store, operation)()


def test_count_estimate_errors_are_not_reported_as_counts(astra):
    store, request = astra
    request.side_effect = [{'status': {'count': 1000, 'moreData': True}}, RuntimeError('estimate unavailable')]
    with pytest.raises(RuntimeError, match='estimate unavailable'):
        store.count_documents()


def test_setup_record_is_written(astra):
    store, request = astra
    request.side_effect = lambda **kw: {'status': {'deletedCount': 0, 'insertedIds': ['id']}}
    control = Doc(page_content='', metadata=DocMetadata(objectId=CONTROL_OBJECT_ID, chunkId=0, isDeleted=True))
    control.embedding = [0] * 1536
    store.addChunks([control], checkCollection=False)
    payloads = [call.kwargs['payload'] for call in request.call_args_list]
    inserted = [doc['meta']['objectId'] for p in payloads if 'insertMany' in p for doc in p['insertMany']['documents']]
    assert inserted == [CONTROL_OBJECT_ID]


def test_setup_record_reads_back_for_the_next_batch(astra):
    store, request = astra
    written = []

    def answer(**kw):
        payload = kw['payload']
        if 'insertMany' in payload:
            written.extend(payload['insertMany']['documents'])
            return {'status': {'insertedIds': [doc['_id'] for doc in payload['insertMany']['documents']]}}
        if 'find' in payload:
            return page(written)
        return {'status': {'deletedCount': 0}}

    request.side_effect = answer
    control = Doc(
        page_content='',
        metadata=DocMetadata(objectId=CONTROL_OBJECT_ID, chunkId=0, vectorSize=1536, modelName='m', isDeleted=True),
    )
    control.embedding = [0] * 1536
    store.addChunks([control], checkCollection=False)
    assert store._checkCollectionExists()
    assert (store.vectorSize, store.modelName) == (1536, 'm')
    # The setup record must clear the near-zero bound that addChunks refuses
    vector = next(iter(store.collection.find({})))['$vector']
    assert sum(x * x for x in vector) ** 0.5 > 1e-6


@pytest.mark.parametrize('checkCollection', [False, True])
@pytest.mark.parametrize('value', [0, float('nan'), float('inf')])
def test_near_zero_chunk_is_refused_before_its_old_chunks_are_deleted(astra, value, checkCollection):
    store, request = astra
    request.side_effect = lambda **kw: {'status': {'deletedCount': 1, 'insertedIds': ['id']}}
    chunk = Doc(page_content='x', metadata=DocMetadata(objectId='obj', chunkId=0))
    chunk.embedding = [value] * 1536
    # With checkCollection the refusal also comes before the collection is created
    with pytest.raises(Exception, match='near-zero or NaN vector'):
        store.addChunks([chunk], checkCollection=checkCollection)
    assert request.call_count == 0


def test_an_empty_embedding_gets_the_missing_embedding_message(astra):
    store, request = astra
    store.collectionLock = threading.Lock()
    store._checkCollectionExists = lambda: False
    chunk = Doc(page_content='x', metadata=DocMetadata(objectId='obj', chunkId=0))
    chunk.embedding = []
    with pytest.raises(Exception, match='Documents have no embedding vectors'):
        store.addChunks([chunk])
    assert request.call_count == 0
