"""get and stats on VectorStoreToolMixin show the time a store records with a new chunk."""

import pytest
from ai.common.schema import Doc, DocMetadata

from ._vectordb_tool_harness import Tools, make_store


def _chunk(chunk_id, **extra):
    """Build a chunk as a driver reads it back; what DocMetadata does not declare arrives as an extra."""
    return Doc(page_content='text', metadata=DocMetadata(objectId='a', chunkId=chunk_id, **extra))


def test_get_carries_the_time_of_a_chunk_that_has_one():
    """An older chunk of the same document has no such key; the order stays that of the chunk IDs."""
    store = make_store(records_ingestion_time=True)
    store.get.return_value = [_chunk(1), _chunk(0, ingestedAt='2026-01-31T09:05:07.123Z')]
    first, second = Tools(store).get({'object_id': 'a'})['chunks']
    assert (first['chunkId'], first['ingestedAt']) == (0, '2026-01-31T09:05:07.123Z')
    assert second['chunkId'] == 1 and 'ingestedAt' not in second


def test_get_shows_no_time_on_a_store_that_does_not_record_it():
    """A value found there was written by someone else."""
    store = make_store()
    store.get.return_value = [_chunk(0, ingestedAt='x')]
    [chunk] = Tools(store).get({'object_id': 'a'})['chunks']
    assert 'ingestedAt' not in chunk


@pytest.mark.parametrize('records', [True, False])
def test_stats_says_whether_the_store_records_it(records):
    assert Tools(make_store(records_ingestion_time=records)).stats({})['records_ingestion_time'] is records
