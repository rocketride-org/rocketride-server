# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Real PostgreSQL regression tests for both vector-store write paths.

Run with the built engine and RR_TEST_PG_DSN pointing to a pgvector database.
Set RR_REQUIRE_DB_TESTS=1 to fail instead of skip when dependencies or the DB
are unavailable. Each test uses a unique table; no existing data is modified.
The Doc models and DocumentStoreBase are real, including their schema row.
"""

import importlib.util
import json
import os
import sys
import types
from pathlib import Path
from uuid import uuid4

import pytest

_REPO = Path(__file__).resolve().parents[2]


def _resolved(logical_type: str, config: dict) -> dict:
    """Resolve a stored node config as the node's IGlobal does: the engine's schema and the real resolver.

    The store reads its configuration by key (``score``, ...), with the schema's
    defaults applied; a raw dict misses every default. ``logical_type`` is the
    service's name in the engine (store_postgres registers as ``postgres``).
    """
    import rocketlib
    from rocketlib.config import resolveConfig

    return resolveConfig(rocketlib.getServiceSchema(logical_type), config)


_REQUIRED = bool(os.environ.get('RR_REQUIRE_DB_TESTS'))


class _DirectLogin:
    """Stands in for the caller's login: it opens the test database as the node's own login does.

    What the login takes from a connection is not what these tests exercise;
    the node's side of that is ``store_postgres/test_connection.py``'s.
    """

    def __init__(self, dsn: str) -> None:
        """
        Args:
            dsn: The test database's DSN.
        """
        self._dsn = dsn

    def connect(self):
        """Open a session on the test server, with the vector type registered, as the node's login does."""
        import psycopg2
        from pgvector.psycopg2 import register_vector

        connection = psycopg2.connect(self._dsn)
        connection.autocommit = True
        register_vector(connection)
        return connection


# One xdist worker runs every module that creates tables in the RR_TEST_PG_DSN
# database (see the group in test_rocketride_db_live.py).
pytestmark = pytest.mark.xdist_group('rocketride_pg_live')


@pytest.fixture(params=['rocketride_vector', 'store_postgres'])
def store_env(monkeypatch, request):
    """Load the source driver and real schema against an isolated table."""
    if _REQUIRED:
        import rocketlib  # noqa: F401
        import psycopg2
        import pgvector  # noqa: F401
    else:
        pytest.importorskip('rocketlib', reason='Run these tests with the built engine')
        psycopg2 = pytest.importorskip('psycopg2')
        pytest.importorskip('pgvector')
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        if _REQUIRED:
            pytest.fail('RR_REQUIRE_DB_TESTS needs RR_TEST_PG_DSN')
        pytest.skip('Set RR_TEST_PG_DSN to a pgvector test database')
    try:
        raw = psycopg2.connect(dsn, connect_timeout=3)
    except psycopg2.OperationalError:
        if _REQUIRED:
            pytest.fail('Required PostgreSQL test database is unavailable')
        pytest.skip('PostgreSQL test database is unavailable')

    store = None
    table = 'rr_write_test_' + uuid4().hex
    try:
        for src in ('packages/ai/src', 'packages/client-python/src', 'nodes/src'):
            monkeypatch.syspath_prepend(str(_REPO / src))
        monkeypatch.setenv('ROCKETRIDE_DB_DSNS', json.dumps({'org': dsn}))
        node = request.param
        driver = 'rocketride_vector' if node == 'rocketride_vector' else 'postgres'
        node_dir = _REPO / 'nodes/src/nodes' / node
        pkg = types.ModuleType(f'nodes.{node}')
        pkg.__path__ = [str(node_dir)]
        monkeypatch.setitem(sys.modules, pkg.__name__, pkg)
        for name in ('IGlobal', driver):
            spec = importlib.util.spec_from_file_location(f'nodes.{node}.{name}', node_dir / f'{name}.py')
            module = importlib.util.module_from_spec(spec)
            monkeypatch.setitem(sys.modules, spec.name, module)
            spec.loader.exec_module(module)
        config = {'collection': table, 'similarity': 'cosine'}
        # rocketride_vector's session opens with the DSN its IGlobal resolved once
        connection = (dsn,)
        if node == 'store_postgres':
            # The session is the store's, opened with the caller's login: a stand-in opens the test database
            config.update(database=psycopg2.extensions.parse_dsn(dsn)['dbname'])
            connection = (_DirectLogin(dsn),)
        store = module.Store(driver, _resolved(driver, config), {}, *connection)
        yield store, raw, table
    finally:
        try:
            if store is not None and store.client is not None:
                store.client.close()
                store.client = None
        finally:
            try:
                raw.rollback()
                with raw.cursor() as cur:
                    cur.execute(f'DROP TABLE IF EXISTS {table}')
                raw.commit()
            finally:
                raw.close()


def _doc(object_id='a', chunk_id=0, content='original', **metadata):
    from rocketride.schema import Doc, DocMetadata

    return Doc(
        page_content=content,
        metadata=DocMetadata(objectId=object_id, chunkId=chunk_id, parent='/test', isDeleted=False, **metadata),
        embedding=[1.0, 0.0, 0.0],
        embedding_model='test-model',
    )


def _rows(conn, table):
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT objectId, chunkId, content FROM {table} WHERE objectId != 'schema' ORDER BY objectId, chunkId"
        )
        return cur.fetchall()


@pytest.mark.parametrize(
    'metadata',
    [{}, {'signature': 'test-signature', 'extraField': 'ignored'}],
    ids=['default-signature', 'signature-and-extra'],
)
def test_real_metadata_and_schema_row_can_be_written(store_env, metadata):
    store, raw, table = store_env
    doc = _doc(**metadata)
    assert 'signature' in doc.metadata.model_dump()
    store.addChunks([doc])
    assert _rows(raw, table) == [('a', 0, 'original')]
    with raw.cursor() as cur:
        cur.execute(f"SELECT modelName, vectorSize FROM {table} WHERE objectId = 'schema'")
        assert cur.fetchall() == [('test-model', 3)]


def test_replacement_preserves_other_documents(store_env):
    store, raw, table = store_env
    store.addChunks([_doc(), _doc(chunk_id=1), _doc('b')])
    store.addChunks([_doc(content='replacement')])
    assert _rows(raw, table) == [('a', 0, 'replacement'), ('b', 0, 'original')]


def test_every_flush_of_one_object_is_kept(store_env):
    """An object written in flushes of 64 chunks keeps all of them; only chunk 0 starts it over (#1986)."""
    store, raw, table = store_env
    for flush in (range(0, 64), range(64, 128), range(128, 153)):
        store.addChunks([_doc('big', chunk_id) for chunk_id in flush])
    assert [chunk_id for _, chunk_id, _ in _rows(raw, table)] == list(range(153))
    store.addChunks([_doc('big', 0, 'again'), _doc('big', 1, 'again')])
    assert _rows(raw, table) == [('big', 0, 'again'), ('big', 1, 'again')]


def test_failed_batch_rolls_back_deletion_and_partial_inserts(store_env):
    import psycopg2

    store, raw, table = store_env
    # Seed directly so the baseline metadata bug cannot mask the delete-before-
    # insert bug. This also exercises the driver with collection checks disabled.
    store._createCollection(3)
    with raw.cursor() as cur:
        cur.execute(
            f"INSERT INTO {table} (objectId, chunkId, content) VALUES ('a', 0, 'original'), ('b', 0, 'original'), ('c', 0, 'untouched')"
        )
    raw.commit()
    bad = _doc('b')
    bad.embedding = [float('nan'), 0.0, 0.0]
    with pytest.raises(psycopg2.DataError, match='NaN'):
        store.addChunks([_doc(content='replacement'), bad], checkCollection=False)
    assert _rows(raw, table) == [('a', 0, 'original'), ('b', 0, 'original'), ('c', 0, 'untouched')]
    # A failed transaction must be rolled back so this same connection works.
    store.addChunks([_doc(content='recovered')], checkCollection=False)
    assert _rows(raw, table) == [('a', 0, 'recovered'), ('b', 0, 'original'), ('c', 0, 'untouched')]


def test_empty_batch_does_not_create_a_collection(store_env):
    store, raw, table = store_env
    store.addChunks([])
    with raw.cursor() as cur:
        cur.execute('SELECT to_regclass(%s)', (table,))
        assert cur.fetchone()[0] is None


def test_listing_skips_the_schema_row_and_deleted_documents(store_env):
    """The listing holds documents only: not the store's schema row, not soft-deleted ones (#2587).

    Both Postgres drivers carry their own copy of the filter, so the fixture's
    parametrisation is what covers store_postgres as well as rocketride_vector.
    """
    store, _, _ = store_env
    other = _doc('b')
    other.metadata.parent = '/other'
    store.addChunks([_doc(), other])
    store.markDeleted(['b'])

    # No None key for the schema row, and the soft-deleted document is gone.
    assert store.getPaths() == {'/test': 'a'}


def _tool(store):
    """The store's tools as a call sees them: the real StoreInstanceBase over the store, tools exposed, writes off.

    The tool switches are call settings (``self.settings``), never the IGlobal's, so they are set the way
    the engine serves a call with no caller: the control's stored values.
    """
    from ai.common.store.store_instance_base import StoreInstanceBase

    tool = StoreInstanceBase.__new__(StoreInstanceBase)
    tool.IGlobal = types.SimpleNamespace(
        store=store, _stores={}, store_for=lambda settings: store, embed_query=None, embed_model_name=None
    )
    tool._settings = {'serverName': 'rrvector', 'expose_tools': True, 'allow_write': False}
    return tool


@pytest.mark.parametrize('repeated_chunk_id', [False, True])
def test_get_tool_pages_past_one_hundred_chunks(store_env, repeated_chunk_id):
    """The tool cap must leave later chunks accessible on both Postgres drivers."""
    store, _, _ = store_env
    # Reverse insertion order to ensure SQL orders before applying pagination.
    store.addChunks([_doc(chunk_id=0 if repeated_chunk_id else i, content=f'chunk {i}') for i in reversed(range(205))])
    tool = _tool(store)

    chunks = []
    for offset, expected_size in [(0, 100), (100, 100), (200, 5), (205, 0)]:
        result = tool.get({'object_id': 'a', 'offset': offset, 'limit': 1000000})
        assert result['success'] is True
        assert len(result['chunks']) == expected_size
        assert (result['total'], result['offset'], result['has_more']) == (205, offset, offset + 100 < 205)
        chunks.extend(result['chunks'])

    expected_ids = [0] * 205 if repeated_chunk_id else list(range(205))
    # Ties on chunkId are ordered by content by the tool, independently of the SQL order.
    if repeated_chunk_id:
        expected_contents = sorted(f'chunk {i}' for i in range(205))
    else:
        expected_contents = [f'chunk {i}' for i in range(205)]
    assert [chunk['chunkId'] for chunk in chunks] == expected_ids
    assert [chunk['content'] for chunk in chunks] == expected_contents


def test_objdir_tool_pages_past_one_thousand_paths(store_env):
    """Capped path listings have stable pages independent of insertion order."""
    store, _, _ = store_env
    docs = []
    for i in reversed(range(1005)):
        doc = _doc(object_id=f'obj-{i:04d}')
        doc.metadata.parent = f'/path-{i:04d}'
        docs.append(doc)
    store.addChunks(docs)
    tool = _tool(store)

    paths = []
    for offset, expected_size in [(0, 1000), (1000, 5), (1005, 0)]:
        result = tool.objdir({'offset': offset, 'limit': 1000000})
        assert result['success'] is True
        assert len(result['paths']) == expected_size
        paths.extend(result['paths'].items())

    assert paths == [(f'/path-{i:04d}', f'obj-{i:04d}') for i in range(1005)]
