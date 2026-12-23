# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""list_documents, purge and the trash report of store_qdrant.

Every test runs on the real client's in-process backend, and once more on a real server when
RR_TEST_QDRANT_URL names one, for example http://127.0.0.1:6333; CI starts none. Each test has its own
collection, dropped afterwards. What only a server can refuse (a facet without its index, a strict-mode
cap) is a stand-in in process and the real thing on a server.
"""

import importlib.util
import os
import sys
import types
from pathlib import Path
from uuid import uuid4

import pytest

_NODE_DIR = Path(__file__).resolve().parents[2] / 'src/nodes/store_qdrant'
_URL = os.environ.get('RR_TEST_QDRANT_URL')


class _Refused(Exception):
    """An answer with an HTTP error status, as the client's UnexpectedResponse carries it."""

    status_code = 400


@pytest.fixture(params=['in-process', 'server'])
def store(request, monkeypatch):
    """The driver on a collection that does not exist yet; ``store.on_server`` says where."""
    if request.param == 'server' and not _URL:
        pytest.skip('Set RR_TEST_QDRANT_URL to a Qdrant test server; CI starts none')
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=lambda *args, **kwargs: None))
    qdrant_client = pytest.importorskip('qdrant_client')
    if qdrant_client.QdrantClient.__module__ != 'qdrant_client.qdrant_client':
        pytest.skip('requires the real qdrant-client, not the protocol mock')
    spec = importlib.util.spec_from_file_location('qdrant_list_under_test', _NODE_DIR / 'qdrant.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    where = {'url': _URL, 'check_compatibility': False} if request.param == 'server' else {'location': ':memory:'}
    client = qdrant_client.QdrantClient(**where)
    name = 'rr_test_' + uuid4().hex
    driver = module.Store('qdrant', {'collection': name, 'score': 0.0}, {}, client)
    driver.on_server = request.param == 'server'
    if not driver.on_server:
        write = client.batch_update_points

        def as_sent(collection_name, update_operations):
            """Write what the HTTP transport would send: without the fields that are None."""
            sent = [type(operation)(**operation.model_dump(exclude_none=True)) for operation in update_operations]
            return write(collection_name=collection_name, update_operations=sent)

        monkeypatch.setattr(client, 'batch_update_points', as_sent)
    yield driver
    client.delete_collection(name)
    client.close()


def _docs(object_id, chunk_ids, parent='/p'):
    """Build one embedded chunk per chunk ID."""
    from ai.common.schema import Doc, DocMetadata

    return [
        Doc(
            page_content='text',
            metadata=DocMetadata(objectId=object_id, chunkId=chunk_id, parent=parent, isDeleted=False),
            embedding=[1.0, 0.0],
            embedding_model='test-model',
        )
        for chunk_id in chunk_ids
    ]


def _tools(store):
    """The store tools on the driver, as a node serves them."""
    from ai.common.store.store_instance_base import StoreInstanceBase

    tool = StoreInstanceBase.__new__(StoreInstanceBase)
    tool.IGlobal = types.SimpleNamespace(
        store=store, _stores={}, store_for=lambda settings: store, embed_query=None, embed_model_name=None
    )
    tool._settings = {'serverName': 'qdrant', 'expose_tools': True, 'allow_write': True}
    return tool


def _row(object_id, chunk_count, parent='/p'):
    """Build one row of a listing."""
    return {'object_id': object_id, 'parent': parent, 'chunk_count': chunk_count}


def _untimed(rows):
    """Drop the ingestion times, which test_store_ingestion_time.py checks."""
    return [{key: value for key, value in row.items() if key != 'ingested_at'} for row in rows]


def test_a_missing_collection_is_empty_and_not_an_error(store):
    """Before the first write there is nothing to list or purge, and the tools are offered."""
    assert store.supports_document_listing is True
    assert store.listDocuments() == []
    assert store.countDocuments() == 0
    assert store.removeTrashed(['a']) == []


def test_listing_has_one_row_per_document_in_object_id_order(store):
    """Every document appears once with its own parent and count; the control row never does."""
    store.addChunks(_docs('c', [0], parent='/other') + _docs('a', [0]) + _docs('b', range(3)) + _docs('B', [0]))
    assert _untimed(store.listDocuments()) == [_row('B', 1), _row('a', 1), _row('b', 3), _row('c', 1, '/other')]
    assert store.countDocuments() == 4
    assert store.listDocuments(deleted=True) == []


def test_pages_follow_each_other_without_a_gap(store):
    """Pages are cut from one order, and a page past the end is empty."""
    ids = [f'doc-{number:02}' for number in range(25)]
    store.addChunks([chunk for object_id in reversed(ids) for chunk in _docs(object_id, [0], parent=f'/{object_id}')])
    pages = [_untimed(store.listDocuments(offset=offset, limit=10)) for offset in (0, 10, 20, 30)]
    assert [len(page) for page in pages] == [10, 10, 5, 0]
    assert [row for page in pages for row in page] == [_row(object_id, 1, f'/{object_id}') for object_id in ids]


def test_the_parent_filter_is_the_exact_path(store):
    """A path that only shares words or a prefix with the filter is not listed."""
    store.addChunks(
        _docs('a', [0], parent='/x/y') + _docs('b', [0], parent='/x') + _docs('c', [0], parent='/X') + _docs('d', [0])
    )
    assert _untimed(store.listDocuments(parent='/x')) == [_row('b', 1, '/x')]
    assert store.countDocuments(parent='/x') == 1


def test_a_document_lists_in_each_state_with_the_chunks_it_has_there(store):
    """The trash lists what was soft-deleted; a chunk without the flag counts as active, as for get."""
    store.addChunks(_docs('a', [0, 1]) + _docs('b', [0]))
    store.markDeleted(['a'])
    store.addChunks(_docs('a', [5]) + _docs('c', [0]))
    from qdrant_client import models

    unflagged = models.Filter(must=[models.FieldCondition(key='meta.objectId', match=models.MatchValue(value='c'))])
    store.client.delete_payload(store.collection, keys=['meta.isDeleted'], points=unflagged, wait=True)
    assert _untimed(store.listDocuments(deleted=True)) == [_row('a', 2)]
    assert store.countDocuments(deleted=True) == 1
    assert _untimed(store.listDocuments()) == [_row('a', 1), _row('b', 1), _row('c', 1)]


def test_parents_are_found_behind_a_document_with_many_chunks(store, monkeypatch):
    """A page of chunks filled by one document does not hide the parents of the others."""
    monkeypatch.setitem(type(store).listDocuments.__globals__, '_OBJDIR_SCROLL_PAGE', 2)
    store.addChunks(_docs('a', range(40), parent='/a') + _docs('b', [0], parent='/b') + _docs('c', [0], parent='/c'))
    assert _untimed(store.listDocuments()) == [_row('a', 40, '/a'), _row('b', 1, '/b'), _row('c', 1, '/c')]


def test_purge_removes_only_trashed_chunks_of_exactly_the_given_objects(store):
    """A live chunk stays, also beside trashed chunks of its own object, and so does a lookalike's trash."""
    ids = ['gone', 'gone ', 'Gone', 'gone/2', 'half']
    store.addChunks([chunk for object_id in ids for chunk in _docs(object_id, range(1, 4))])
    store.markDeleted(ids)
    store.addChunks(_docs('half', [9]) + _docs('live', [0]))

    assert store.removeTrashed(['live', 'gone', 'half', 'never']) == ['live', 'half']
    assert _untimed(store.listDocuments(deleted=True)) == [_row('Gone', 3), _row('gone ', 3), _row('gone/2', 3)]
    assert _untimed(store.listDocuments()) == [_row('half', 1), _row('live', 1)]
    assert store.doesCollectionExist('test-model') is True  # the control row, trashed by design, is still there


def test_a_write_names_its_objects_that_were_in_the_trash(store):
    """Only the batch's own trashed objects are named, in batch order; an empty list says nothing was."""
    # More trashed chunks than one read returns, so 'b' is found only by asking again without 'a'
    assert (
        store.addChunks(
            _docs('a', range(150)) + _docs('b', [0]) + _docs('b ', [0]) + _docs('live', [0]), reportTrash=True
        )
        == []
    )
    store.markDeleted(['a', 'b', 'b '])
    assert store.addChunks(_docs('live', [1]) + _docs('b', [0]) + _docs('a', [0]), reportTrash=True) == ['b', 'a']
    assert _untimed(store.listDocuments()) == [_row('a', 1), _row('b', 1), _row('live', 2)]


def test_a_data_lane_write_does_not_read_the_trash(store, monkeypatch):
    """The lane has no use for the answer, so it does not pay the request."""
    store.addChunks(_docs('a', [0]))
    store.markDeleted(['a'])
    reads = []
    monkeypatch.setattr(store, '_trashed', lambda objectIds: reads.append(objectIds) or [])
    assert store.addChunks(_docs('a', [0])) is None
    assert reads == []


def test_a_failed_trash_read_does_not_fail_the_write(store, monkeypatch):
    """The report is lost (None: not checked), the chunk is written."""
    store.addChunks(_docs('a', [0]))

    def refuse(objectIds):
        """Fail like a client whose server refused the read."""
        raise _Refused

    monkeypatch.setattr(store, '_trashed', refuse)
    assert store.addChunks(_docs('b', [0]), reportTrash=True) is None
    assert store.countDocuments() == 2


def test_a_collection_that_refuses_the_facet_keeps_stats_working(store, monkeypatch):
    """Without the index (or on a server before facets) nothing is listed, and stats still answers."""
    store.addChunks(_docs('a', [0]))
    if store.on_server:
        store.client.delete_payload_index(store.collection, 'meta.objectId', wait=True)
    else:

        def refuse(**_kwargs):
            """Refuse the facet as a server does."""
            raise _Refused

        monkeypatch.setattr(store.client, 'facet', refuse)
    tools = _tools(store)
    assert store.supports_document_listing is False
    stats = tools.stats({})
    assert (stats['success'], stats['document_count'], stats['count']) == (True, None, 2)
    assert tools.list_documents({})['success'] is False


def _strict_mode(store, monkeypatch, cap, enabled=True):
    """Set the collection's strict-mode cap: on a server for real, in process by a stand-in that refuses as it does."""
    if store.on_server:
        from qdrant_client import models

        strict = models.StrictModeConfig(enabled=enabled, max_query_limit=cap)
        store.client.update_collection(store.collection, strict_mode_config=strict)
        return
    real = store.client.get_collection

    def capped(**kwargs):
        """Report the cap a server's strict mode would."""
        info = real(**kwargs)
        info.config.strict_mode_config = types.SimpleNamespace(enabled=enabled, max_query_limit=cap)
        return info

    def refusing(request):
        """Wrap a request that a server refuses over the cap."""

        def send(**kwargs):
            """Refuse a read over the cap."""
            if enabled and kwargs['limit'] > cap:
                raise _Refused
            return request(**kwargs)

        return send

    monkeypatch.setattr(store.client, 'get_collection', capped)
    monkeypatch.setattr(store.client, 'scroll', refusing(store.client.scroll))
    monkeypatch.setattr(store.client, 'facet', refusing(store.client.facet))


def test_a_strict_mode_cap_never_cuts_a_listing_short(store, monkeypatch):
    """Below the cap the collection lists in full; once it may not fit, the listing is refused."""
    store.addChunks(_docs('a', [0]) + _docs('b', [0]))
    _strict_mode(store, monkeypatch, 30)
    assert store.supports_document_listing is True
    assert _untimed(store.listDocuments()) == [_row('a', 1), _row('b', 1)]

    # With the control row and these two, exactly as many points as the cap; 30 documents then fill it
    store.addChunks([chunk for number in range(27) for chunk in _docs(f'more-{number}', [0])])
    assert store.supports_document_listing is False
    store.addChunks(_docs('last', [0]))
    with pytest.raises(ValueError, match='strict mode'):
        store.listDocuments()


def test_a_cap_of_a_strict_mode_that_is_off_does_not_count(store, monkeypatch):
    """The server ignores the cap then, and so does the driver."""
    store.addChunks([chunk for number in range(5) for chunk in _docs(f'doc-{number}', [0])])
    _strict_mode(store, monkeypatch, 2, enabled=False)
    assert store.supports_document_listing is True
    assert len(store.listDocuments()) == 5


def test_purge_and_the_trash_report_keep_to_a_strict_mode_cap(store, monkeypatch):
    """Neither asks for more chunks than the cap allows, so a purge that deleted does not end in an error."""
    store.addChunks(_docs('a', range(40)) + _docs('b', range(40)) + _docs('live', [0]))
    store.markDeleted(['a', 'b'])
    _strict_mode(store, monkeypatch, 30)
    assert store.addChunks(_docs('b', [99]) + _docs('a', [99]), reportTrash=True) == ['b', 'a']
    assert store.removeTrashed(['a', 'live', 'never']) == ['a', 'live']


def test_the_purge_waits_for_its_delete(store, monkeypatch):
    """What is still stored is read after the delete is done, not while it is queued."""
    store.addChunks(_docs('a', [0]))
    delete, waits = store.client.delete, []
    monkeypatch.setattr(store.client, 'delete', lambda **kw: waits.append(kw.get('wait')) or delete(**kw))
    store.removeTrashed(['a'])
    assert waits == [True]


def test_more_documents_than_can_be_counted_are_refused_in_words(store, monkeypatch):
    """Over the bound a listing says so and stats leaves the count out; an exact parent path narrows it."""
    bound = 5
    monkeypatch.setitem(type(store).listDocuments.__globals__, '_FACET_DOCUMENTS', bound)
    store.addChunks([chunk for number in range(bound) for chunk in _docs(f'doc-{number}', [0, 1])])
    facet, exact = store.client.facet, []
    monkeypatch.setattr(store.client, 'facet', lambda **kw: exact.append(kw.get('exact')) or facet(**kw))
    tools = _tools(store)
    page = tools.list_documents({'limit': 2})
    assert (len(page['documents']), page['total'], page['has_more']) == (2, bound, True)
    # The support check, a fast look at how many there are, and one count for both the page and its total
    assert exact == [None, False, True]

    store.addChunks(_docs('one-more', [0], parent='/other'))
    exact.clear()
    refused = tools.list_documents({})
    assert refused['success'] is False
    assert refused['error'].startswith('list_documents: more than 5 documents match, which Qdrant takes too long')
    assert exact == [False]  # the slow count is not started
    stats = tools.stats({})
    assert (stats['success'], stats['document_count'], stats['count']) == (True, None, 2 * bound + 2)
    assert _untimed(tools.list_documents({'parent': '/other'})['documents']) == [_row('one-more', 1, '/other')]


def test_stats_answers_when_the_count_times_out(store, monkeypatch):
    """The count has a timeout of its own, and stats goes on without it."""
    store.addChunks(_docs('a', [0]))
    assert store.supports_document_listing is True
    waited = []

    def slow(**kwargs):
        """Give up as the client does when the server takes longer than it was given."""
        waited.append(kwargs['timeout'])
        raise TimeoutError('timed out')

    monkeypatch.setattr(store.client, 'facet', slow)
    stats = _tools(store).stats({})
    assert (stats['success'], stats['document_count'], stats['count']) == (True, None, 2)
    assert waited == [10]


def test_an_unreachable_server_is_not_reported_as_a_store_that_cannot_list(store, monkeypatch):
    """A failure that is no answer leaves the tool in place, so that its own call names the error."""

    def unreachable(**_kwargs):
        """Fail without an HTTP status."""
        raise ConnectionError('no route')

    with monkeypatch.context() as patch:
        patch.setattr(store.client, 'collection_exists', unreachable)
        assert store.supports_document_listing is True


def test_the_support_check_is_not_repeated(store, monkeypatch):
    """Once a collection is known to list, reading the flag sends nothing."""
    store.addChunks(_docs('a', [0]))
    assert store.supports_document_listing is True

    def refuse(**_kwargs):
        """Answer a repeated check with a refusal, which would turn the flag off."""
        raise _Refused

    with monkeypatch.context() as patch:
        patch.setattr(store.client, 'collection_exists', refuse)
        assert store.supports_document_listing is True


def test_the_tools_list_and_purge_through_the_driver(store):
    """The agent's own path: list, trash, list the trash, purge, and what stats counts."""
    tools = _tools(store)
    store.addChunks(_docs('a', [0, 1]) + _docs('b', [0]) + _docs('c', [0]))
    page = tools.list_documents({'limit': 2})
    assert (_untimed(page['documents']), page['total'], page['has_more']) == ([_row('a', 2), _row('b', 1)], 3, True)

    tools.soft_delete({'object_ids': ['a', 'b']})
    assert tools.list_documents({'deleted': True})['total'] == 2
    assert tools.stats({})['document_count'] == 1
    upserted = tools.upsert(
        {'documents': [{'object_id': 'b', 'content': 'new', 'embedding': [1.0, 0.0], 'embedding_model': 'test-model'}]}
    )
    assert (upserted['success'], upserted['was_trashed']) == (True, ['b'])
    assert tools.purge({'object_ids': ['a', 'b']}) == {'success': True, 'object_ids': ['a', 'b'], 'kept': ['b']}
    assert tools.list_documents({'deleted': True})['documents'] == []
    assert {'list_documents', 'purge'} <= set(tools._collect_tool_methods())


def test_a_listing_shows_when_each_document_was_started(store):
    """The time of chunk 0 in the listed state; a document without one, or from before, has no such key."""
    times = iter(['control', 't1', 't2', None, 't3', 't4'])
    store.ingestionTime = lambda: next(times)
    store.addChunks(_docs('a', [0, 1]) + _docs('no-first', [4]))
    store.addChunks(_docs('a', [2]))  # a later batch of the same document
    store.addChunks(_docs('old', [0]))  # one without a time
    wanted = [{**_row('a', 3), 'ingested_at': 't1'}, _row('no-first', 1), _row('old', 1)]
    assert store.listDocuments() == wanted
    assert store.listDocuments(parent='/p') == wanted

    store.markDeleted(['a'])
    assert store.listDocuments(deleted=True) == [{**_row('a', 3), 'ingested_at': 't1'}]
    store.addChunks(_docs('a', [5]))  # live again without a first chunk
    assert store.listDocuments()[0] == _row('a', 1)
    store.addChunks(_docs('a', [0]))  # and now written from it
    assert store.listDocuments()[0] == {**_row('a', 1), 'ingested_at': 't4'}


def test_get_returns_the_time_of_each_chunk(store):
    """The tools read it back from the store, and stats says that the store records it."""
    times = iter(['control', 't1', 't2'])
    store.ingestionTime = lambda: next(times)
    tools = _tools(store)
    store.addChunks(_docs('a', [0]))
    store.addChunks(_docs('a', [1]))
    assert [chunk['ingestedAt'] for chunk in tools.get({'object_id': 'a'})['chunks']] == ['t1', 't2']
    tools.soft_delete({'object_ids': ['a']})
    tools.restore({'object_ids': ['a']})
    assert [chunk['ingestedAt'] for chunk in tools.get({'object_id': 'a'})['chunks']] == ['t1', 't2']
    assert tools.stats({})['records_ingestion_time'] is True
