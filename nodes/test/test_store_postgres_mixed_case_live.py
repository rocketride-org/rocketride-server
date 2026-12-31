# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Live tests for a store_postgres table configured with capitals.

The store names its table unquoted, so PostgreSQL folds ``MixedDocs`` to
``mixeddocs``. The store must see the table it writes. Runs with the built
engine and RR_TEST_PG_DSN like test_vector_store_writes_live.py, whose fixture
it shares; set RR_REQUIRE_DB_TESTS=1 to fail instead of skip.
"""

import pytest

from .test_vector_store_writes_live import _doc, _rows
from .test_vector_store_writes_live import store_env as _shared_store_env

# pytest registers a fixture under the name it is bound to in the module, so the
# shared fixture serves this file as store_env too.
store_env = _shared_store_env

# One xdist worker runs every module that creates tables in the RR_TEST_PG_DSN database.
pytestmark = pytest.mark.xdist_group('rocketride_pg_live')


@pytest.fixture
def mixed_env(store_env):
    """The shared store with its table's name configured in capitals; the fixture drops the same, folded, table."""
    store, raw, table = store_env
    store.collection = table.upper()
    return store, raw, table


def _setup_rows(raw, table):
    with raw.cursor() as cur:
        cur.execute(f"SELECT id, modelName, vectorSize FROM {table} WHERE objectId = 'schema'")
        return cur.fetchall()


def test_written_documents_are_read_back(mixed_env):
    from rocketride.schema import DocFilter

    store, _, _ = mixed_env
    store.addChunks([_doc(content='one '), _doc(chunk_id=1, content='two'), _doc('b')])

    assert store.count_documents() == 4  # three chunks and the setup record
    assert store.countDocuments() == 2
    assert [doc.page_content for doc in store.get(DocFilter(objectIds=['a'], limit=10))] == ['one ', 'two']
    rendered = []
    store.render('a', rendered.append)
    assert rendered == ['one two']


def test_trash_restore_and_remove_change_the_rows(mixed_env):
    store, raw, table = mixed_env
    store.addChunks([_doc(), _doc('b')])

    assert store.markDeleted(['a']) == 1
    assert store.countDocuments(deleted=True) == 1
    assert store.markActive(['a']) == 1
    assert store.countDocuments() == 2
    store.remove(['a'])
    assert _rows(raw, table) == [('b', 0, 'original')]


def test_a_second_write_keeps_the_setup_record_and_checks_the_model(mixed_env):
    store, raw, table = mixed_env
    store.addChunks([_doc()])
    setup = _setup_rows(raw, table)
    raw.commit()

    store.addChunks([_doc('b')])
    assert _setup_rows(raw, table) == setup

    other = _doc('c')
    other.embedding_model = 'other-model'
    with pytest.raises(Exception, match='uses test-model but the document was encoded with other-model'):
        store.addChunks([other])
    assert _rows(raw, table) == [('a', 0, 'original'), ('b', 0, 'original')]
