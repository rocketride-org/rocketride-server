# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A write to store_milvus reports the objects it found in the trash, and the tools it cannot back stay off.

The driver runs against a stand-in client that answers the two filters used here; the filters' exact text is
pinned too, since a string Milvus cannot parse makes it refuse the whole request. The same behaviour
on a real server is in ``test_store_milvus_live.py``.
"""

import ast
import importlib.util
import re
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_NODE_DIR = Path(__file__).resolve().parents[2] / 'src/nodes/store_milvus'


class _Client:
    """The rows of one collection, by ID, and the calls ``addChunks`` makes on them."""

    def __init__(self):
        """Start empty."""
        self.rows = {}
        self.fail_query = False
        self.queries = 0

    def _matching(self, expression):
        """Return the IDs of the rows a filter matches: ``objectId in [...]``, and ``isDeleted == True`` if it is there."""
        wanted = ast.literal_eval(re.search(r"meta\['objectId'\] in (\[.*?\])(?: and |$)", expression).group(1))
        trashed_only = "meta['isDeleted'] == True" in expression
        return [
            key
            for key, row in self.rows.items()
            if row['meta']['objectId'] in wanted and (row['meta']['isDeleted'] or not trashed_only)
        ]

    def query(self, collection_name, filter, output_fields, limit, consistency_level):
        """Return one page of the matching rows."""
        self.queries += 1
        if self.fail_query:
            raise RuntimeError('query refused')
        return [{'meta': self.rows[key]['meta']} for key in self._matching(filter)[:limit]]

    def get(self, collection_name, ids, output_fields, consistency_level):
        """Return the stored rows with these IDs."""
        return [{'id': key, 'meta': self.rows[key]['meta']} for key in ids if key in self.rows]

    def delete(self, collection_name, filter):
        """Drop the matching rows."""
        for key in self._matching(filter):
            del self.rows[key]

    def upsert(self, collection_name, data):
        """Write each row under its ID."""
        self.rows.update({int(row['id']): row for row in data})


@pytest.fixture
def store(monkeypatch):
    """A Milvus Store loaded from source on a stand-in client, with an existing collection."""
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=lambda *args, **kwargs: None))
    monkeypatch.setitem(sys.modules, 'pymilvus', MagicMock())
    spec = importlib.util.spec_from_file_location('milvus_exact_under_test', _NODE_DIR / 'milvus.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    store = module.Store.__new__(module.Store)
    store.collection = 'documents'
    store.bulkInsertBatchSize = 50
    store.client = _Client()
    store.createCollection = lambda chunks: True
    return store


def _chunks(object_id, chunk_ids, deleted=False):
    """Build one embedded chunk per chunk ID."""
    from ai.common.schema import Doc, DocMetadata

    return [
        Doc(
            page_content='text',
            metadata=DocMetadata(objectId=object_id, chunkId=chunk_id, parent='/p', isDeleted=deleted),
            embedding=[1.0, 0.0],
        )
        for chunk_id in chunk_ids
    ]


def test_a_write_names_its_objects_that_were_in_the_trash(store):
    """Only the batch's own trashed objects are named, in batch order, and their new chunks are live."""
    # More trashed chunks than one read returns, so 'b' is found only by asking again without 'a'
    store.addChunks(_chunks('a', range(150), deleted=True) + _chunks('b', [0], deleted=True))
    store.addChunks(_chunks('b ', [0], deleted=True) + _chunks('live', [0]))

    assert store.addChunks(_chunks('live', [1]) + _chunks('b', [0]) + _chunks('a', [0]), reportTrash=True) == ['b', 'a']
    live = [row['meta']['objectId'] for row in store.client.rows.values() if not row['meta']['isDeleted']]
    assert sorted(live) == ['a', 'b', 'live', 'live']


def test_a_write_with_nothing_in_the_trash_costs_one_read(store):
    """An empty list says the trash was checked; it takes a single query."""
    assert store.addChunks(_chunks('a', [0, 1]) + _chunks('b', [0]), reportTrash=True) == []
    assert store.client.queries == 1


def test_a_data_lane_write_does_not_read_the_trash(store):
    """The lane has no use for the answer, so it does not pay the query."""
    store.addChunks(_chunks('a', [0], deleted=True))
    assert store.addChunks(_chunks('a', [0])) is None
    assert store.client.queries == 0


def test_a_failed_trash_read_does_not_fail_the_write(store):
    """The report is lost (None: not checked), the chunks are written."""
    store.client.fail_query = True
    assert store.addChunks(_chunks('a', [0]), reportTrash=True) is None
    assert len(store.client.rows) == 1


def test_listing_and_purge_are_not_offered(store):
    """Milvus deletes by filter in two steps and cannot group documents, so the driver claims neither."""
    assert store.exact_object_match is True
    assert store.supports_purge is False
    assert store.supports_document_listing is False


# Each kind of character a filter's string must escape, with the text Milvus reads back as that character.
# Milvus has no surrogate pairs, so an emoji is one eight-digit escape.
_ESCAPED = {
    'quote': ("a'b", r'a\'b'),
    'double quote': ('a"b', 'a"b'),
    'backslash': ('a' + chr(92) + 'b', r'a\\b'),
    'emoji': ('a' + chr(0x1F600), 'a' + chr(92) + 'U0001f600'),
    'rare Han': (chr(0x20000), chr(92) + 'U00020000'),
    'accent': (chr(0xE9), chr(92) + 'u00e9'),
    'control': ('a' + chr(0) + chr(9), 'a' + chr(92) + 'u0000' + chr(92) + 'u0009'),
    'line break': ('a\r\n', r'a\r\n'),
}


@pytest.mark.parametrize('raw, escaped', _ESCAPED.values(), ids=_ESCAPED)
def test_every_filter_escapes_its_strings(store, raw, escaped):
    """Each filter the driver builds from a string holds exactly the literal Milvus reads as that string."""
    from ai.common.schema import DocFilter, QuestionText

    client = store.client = MagicMock()
    client.get.return_value = []
    client.query.return_value = []
    store.timeout = store.renderChunkSize = 1000
    store.doesCollectionExist = lambda *args: True

    def sent(method, call):
        """Return the filter of the last request ``call`` makes with a client method."""
        method.reset_mock()
        call()
        return method.call_args.kwargs['filter']

    one, many = f"'{escaped}'", f"['{escaped}']"
    assert sent(client.delete, lambda: store.addChunks(_chunks(raw, [0]))) == f"meta['objectId'] in {many}"
    assert sent(client.query, lambda: store._trashed([raw])) == (
        f"meta['objectId'] in {many} and meta['isDeleted'] == True"
    )
    assert f"meta['objectId'] in {many}" in sent(client.delete, lambda: store.remove([raw]))
    assert f"meta['objectId'] in {many}" in sent(client.query, lambda: store.markDeleted([raw]))
    assert f"meta['objectId'] in {many}" in sent(client.query, lambda: store.markActive([raw]))
    assert f"meta['parent'] == {one}" in sent(client.query, lambda: store.getPaths(raw))
    assert one in sent(client.query, lambda: store.render(raw, lambda text: None))
    for name, value, literal in (('objectIds', [raw], many), ('nodeId', raw, one), ('parent', raw, one)):
        assert literal in sent(client.query, lambda: store.get(DocFilter(**{name: value})))
    if chr(92) not in raw:
        question = QuestionText(text=raw)
        assert f"content like '%{escaped}%'" in sent(client.query, lambda: store.searchKeyword(question, DocFilter()))
