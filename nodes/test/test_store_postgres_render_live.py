# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Live tests of the text store_postgres renders from a chunk with NULL content and from a repeated chunkId.

The store's own writes can leave both: addChunks stores a page_content of None as
NULL, and it deletes an object's old rows only when the batch holds its chunk 0, so
a batch sent again without chunk 0 adds a second row per chunkId. The tests insert
the rows directly only to control their ids.

The vector door renders such rows the same way (``_render`` in
packages/ai/src/ai/doors/vector.py). The store, its isolated table and the
RR_TEST_PG_DSN / RR_REQUIRE_DB_TESTS switches are those of
test_vector_store_writes_live.py.
"""

import re
import sys
import types
from typing import List, Optional, Tuple

import pytest

from .test_vector_store_writes_live import store_env as _shared_store_env

# pytest registers a fixture under the name it is bound to in the module, so the
# shared fixture serves this file as store_env too.
store_env = _shared_store_env

# The worker that runs every module writing the RR_TEST_PG_DSN database
pytestmark = pytest.mark.xdist_group('rocketride_pg_live')


def _seed(store, raw, table: str, rows: List[Tuple[int, int, Optional[str]]]) -> None:
    """Create the store's table and insert object 'a' as (id, chunkId, content) rows, in the order given."""
    store._createCollection(3)
    with raw.cursor() as cur:
        cur.executemany(f"INSERT INTO {table} (id, objectId, chunkId, content) VALUES (%s, 'a', %s, %s)", rows)
    raw.commit()
    # A small window: the default allocates 32M list slots per call
    store.renderChunkSize = 16


def _render(store) -> List[str]:
    """Every text render sends for object 'a'."""
    rendered: List[str] = []
    store.render('a', rendered.append)
    return rendered


def test_null_content_renders_as_empty_text(store_env):
    """A chunk stored with NULL content adds nothing to the text; it does not fail the render."""
    store, raw, table = store_env
    _seed(store, raw, table, [(1, 0, 'one '), (2, 1, None), (3, 2, 'three')])
    assert _render(store) == ['one three']


@pytest.mark.parametrize('ids', [(3, 2, 1), (2, 3, 1)], ids=['descending', 'mixed'])
def test_a_repeated_chunk_id_renders_the_highest_id(store_env, ids):
    """Of the rows sharing a chunkId the highest id is rendered, in whatever order the table holds them."""
    store, raw, table = store_env
    _seed(store, raw, table, [(row_id, 0, f'row {row_id}') for row_id in ids] + [(4, 1, ', end')])
    assert _render(store) == ['row 3, end']


def test_render_orders_by_chunk_id_then_id(monkeypatch):
    """The query itself orders a repeated chunkId by id: without it PostgreSQL may return ties in any order. No database."""
    # The import installs the node's packages; on Windows that cannot replace a psycopg2 another test has loaded
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=lambda *args, **kwargs: None))
    from nodes.store_postgres.postgres import SQL_QUERIES

    assert re.search(r'ORDER\s+BY\s+chunkId\s*,\s*id(\s+ASC)?\s*;?\s*$', SQL_QUERIES['render_document'], re.IGNORECASE)
