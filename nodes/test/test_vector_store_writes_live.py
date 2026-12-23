# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Live regression tests for the vector-store write paths: store_postgres on PostgreSQL, rocketride_vector on its door.

store_postgres keeps its own pgvector SQL in the engine, so its driver runs
here against a real database: the built engine and RR_TEST_PG_DSN pointing to
a pgvector database. Each test uses a unique table; no existing data is
modified. The Doc models and DocumentStoreBase are real, including their
schema row.

rocketride_vector has no SQL in the engine any more: its Store calls the
instance's vector door, and the server's vector backend runs the statements.
Its write-path regressions (an object's chunk 0 starts it over and nothing
else does, #1986; the tools page past their caps) therefore run end to end
through a running server, with the rig of test_rocketride_vector_tools_live.py,
opt-in as that file is (ROCKETRIDE_URI named and RR_TEST_LIVE_SERVER=1). Nothing there holds a DSN.

Set RR_REQUIRE_DB_TESTS=1 to fail instead of skip when dependencies, the
database or the server are unavailable.
"""

import importlib.util
import os
import sys
import types
from pathlib import Path
from typing import Any, Dict, List, Tuple
from uuid import uuid4

import pytest

from .test_rocketride_vector_tools_live import _ENABLED as _DOOR_ENABLED
from .test_rocketride_vector_tools_live import _unit_vec
from .test_rocketride_vector_tools_live import rig  # noqa: F401 - the door tests' fixture

_REPO = Path(__file__).resolve().parents[2]


def _resolved(logical_type: str, config: dict) -> dict:
    """Resolve a stored node config as the node's IGlobal does: the engine's schema and the real resolver.

    The store reads its configuration by key (``score``, ...), with the schema's
    defaults applied; a raw dict misses every default. ``logical_type`` is the
    service's name in the engine (store_postgres registers as ``rocketride.postgres``).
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
# database or writes the shared door collections.
pytestmark = pytest.mark.xdist_group('rocketride_pg_live')


@pytest.fixture(params=['store_postgres'])
def store_env(monkeypatch):
    """Load store_postgres's driver and real schema against an isolated table.

    rocketride_vector has no engine-side driver to load: its cases are the door tests below.
    """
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
        node, driver = 'store_postgres', 'postgres'
        node_dir = _REPO / 'nodes/src/nodes' / node
        pkg = types.ModuleType(f'nodes.{node}')
        pkg.__path__ = [str(node_dir)]
        monkeypatch.setitem(sys.modules, pkg.__name__, pkg)
        for name in ('IGlobal', driver):
            spec = importlib.util.spec_from_file_location(f'nodes.{node}.{name}', node_dir / f'{name}.py')
            module = importlib.util.module_from_spec(spec)
            monkeypatch.setitem(sys.modules, spec.name, module)
            spec.loader.exec_module(module)
        # The session is the store's, opened with the caller's login: a stand-in opens the test database
        config = {'collection': table, 'similarity': 'cosine', 'database': psycopg2.extensions.parse_dsn(dsn)['dbname']}
        store = module.Store(driver, _resolved(f'rocketride.{driver}', config), {}, _DirectLogin(dsn))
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


def test_a_resent_chunk_replaces_its_stored_copy(store_env):
    """A batch without chunk 0 replaces the rows of its (object, chunk) keys; an object sharing a token is kept."""
    store, raw, table = store_env
    store.addChunks([_doc(object_id, chunk_id) for object_id in ('x', 'x y') for chunk_id in range(3)])
    store.addChunks([_doc('x', chunk_id, 'new') for chunk_id in (1, 2)])
    assert _rows(raw, table) == [
        ('x', 0, 'original'),
        ('x', 1, 'new'),
        ('x', 2, 'new'),
        ('x y', 0, 'original'),
        ('x y', 1, 'original'),
        ('x y', 2, 'original'),
    ]


def test_failed_batch_rolls_back_deletion_and_partial_inserts(store_env):
    import psycopg2

    store, raw, table = store_env
    # Seed directly so the baseline metadata bug cannot mask the delete-before-
    # insert bug. This also exercises the driver with collection checks disabled.
    store._createCollection(3)
    with raw.cursor() as cur:
        cur.execute(
            f"INSERT INTO {table} (objectId, chunkId, content) VALUES ('a', 0, 'original'), ('b', 0, 'original'), ('c', 0, 'untouched'), ('c', 1, 'untouched')"
        )
    raw.commit()
    bad = _doc('b')
    bad.embedding = [float('nan'), 0.0, 0.0]
    with pytest.raises(psycopg2.DataError, match='NaN'):
        store.addChunks([_doc(content='replacement'), _doc('c', 1, 'replacement'), bad], checkCollection=False)
    assert _rows(raw, table) == [
        ('a', 0, 'original'),
        ('b', 0, 'original'),
        ('c', 0, 'untouched'),
        ('c', 1, 'untouched'),
    ]
    # A failed transaction must be rolled back so this same connection works.
    store.addChunks([_doc(content='recovered')], checkCollection=False)
    assert _rows(raw, table) == [
        ('a', 0, 'recovered'),
        ('b', 0, 'original'),
        ('c', 0, 'untouched'),
        ('c', 1, 'untouched'),
    ]


def test_empty_batch_does_not_create_a_collection(store_env):
    store, raw, table = store_env
    store.addChunks([])
    with raw.cursor() as cur:
        cur.execute('SELECT to_regclass(%s)', (table,))
        assert cur.fetchone()[0] is None


def test_listing_skips_the_schema_row_and_deleted_documents(store_env):
    """The listing holds documents only: not the store's schema row, not soft-deleted ones (#2587).

    rocketride_vector's listing is the server's now; its round trip in
    test_rocketride_vector_tools_live.py checks the same through the tools.
    """
    store, _, _ = store_env
    other = _doc('b')
    other.metadata.parent = '/other'
    store.addChunks([_doc(), other])
    store.markDeleted(['b'])

    # No None key for the schema row, and the soft-deleted document is gone.
    assert store.getPaths() == {'/test': 'a'}


def test_render_joins_the_stored_chunks_in_chunk_order(store_env):
    """Render sends exactly the document's text: chunkId order, no separator, a missing chunkId skipped.

    The door's render of the same chunks is pinned in packages/ai/tests/ai/doors/test_vector.py.
    """
    store, _, _ = store_env
    texts = [(2, ' three\n'), (0, 'One, '), (5, 'five é😀'), (1, 'two'), (3, '')]
    store.addChunks([_doc('a', chunk_id, text) for chunk_id, text in texts] + [_doc('b', 0, 'other')])

    rendered: List[str] = []
    store.render('a', rendered.append)
    assert rendered == ['One, two three\nfive é😀']

    rendered.clear()
    store.render('none', rendered.append)
    assert rendered == []


def test_render_sends_one_text_per_window_of_chunk_ids(store_env):
    """A document longer than renderChunkSize is sent window by window, with nothing lost or sent twice.

    That holds for contiguous chunk ids, as here: a window with a missing id is the last one sent.
    """
    store, _, _ = store_env
    store.addChunks([_doc('a', chunk_id, f'{chunk_id};') for chunk_id in (4, 1, 3, 0, 2)])
    store.renderChunkSize = 2

    rendered: List[str] = []
    store.render('a', rendered.append)
    assert rendered == ['0;1;', '2;3;', '4;']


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


def _states(conn, table):
    """Every stored chunk as (objectId, chunkId, content, isDeleted)."""
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT objectId, chunkId, content, isDeleted FROM {table} WHERE objectId != 'schema' ORDER BY 1, 2"
        )
        return cur.fetchall()


def test_reingest_of_a_trashed_object_is_live_and_the_answer_names_it(store_env):
    store, raw, table = store_env
    tool = _tool(store)
    tool._settings['allow_write'] = True
    store.addChunks([_doc('a', 0), _doc('a', 1), _doc('b', 0)])
    store.markDeleted(['a'])

    again = {'content': 'again', 'embedding': [1.0, 0.0, 0.0], 'embedding_model': 'test-model'}
    documents = [{**again, 'object_id': 'a'}, {**again, 'object_id': 'b'}]

    assert tool.upsert({'documents': documents}) == {
        'success': True,
        'count': 2,
        'skipped': 0,
        'was_trashed': ['a'],
    }
    assert _states(raw, table) == [('a', 0, 'again', False), ('b', 0, 'again', False)]
    # Out of the trash now, so the next write has nothing to report.
    assert tool.upsert({'documents': documents}) == {'success': True, 'count': 2, 'skipped': 0}


def test_a_chunk_added_to_a_trashed_object_is_live_and_leaves_the_others_in_the_trash(store_env):
    store, raw, table = store_env
    store.addChunks([_doc('a', chunk_id) for chunk_id in range(3)])
    store.markDeleted(['a'])

    assert store.addChunks([_doc('a', 1, 'again')], reportTrash=True) == ['a']
    assert _states(raw, table) == [
        ('a', 0, 'original', True),
        ('a', 1, 'again', False),
        ('a', 2, 'original', True),
    ]


@pytest.mark.parametrize('repeated_chunk_id', [False, True])
def test_get_tool_pages_past_one_hundred_chunks(store_env, repeated_chunk_id):
    """The tool cap must leave later chunks accessible."""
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


# ==== rocketride_vector: the same regressions through the vector door =================

#: The collection the door tests write, apart from the tools file's.
DOOR_TABLE = 'rr_vec_writes_e2e'


def _door(test):
    """Mark a door test: async, and opt-in as test_rocketride_vector_tools_live.py is (it writes the server's databases)."""
    skip = pytest.mark.skipif(
        not _DOOR_ENABLED,
        reason='set ROCKETRIDE_URI to a test server and RR_TEST_LIVE_SERVER=1 to run (the nodes:test bracket sets both)',
    )
    return skip(pytest.mark.asyncio(test))


def _door_chunks(object_id: str, chunk_ids, content: str = 'original', parent: str = '/test') -> List[Dict[str, Any]]:
    """Upsert documents for one object: one per chunk id, each numbered explicitly, one embedding for all."""
    return [
        {
            'content': f'{content} {chunk_id}',
            'object_id': object_id,
            'metadata': {'parent': parent, 'chunkId': chunk_id},
            'embedding': _unit_vec(1),
            'embedding_model': 'test-model',
        }
        for chunk_id in chunk_ids
    ]


async def _door_rows(call, object_id: str) -> List[Tuple[int, str]]:
    """Every chunk of one object as ``(chunkId, content)``, read page by page through the get tool."""
    rows: List[Tuple[int, str]] = []
    offset = 0
    while True:
        page = await call('get', object_id=object_id, offset=offset)
        if not page.get('success'):
            return rows
        rows.extend((chunk['chunkId'], chunk['content']) for chunk in page['chunks'])
        if not page['has_more']:
            return rows
        offset += len(page['chunks'])


async def _door_call(door_rig, **options):
    """An emptied DOOR_TABLE and the tool caller of a pipeline that may write it."""
    start, empty = door_rig
    await empty(collection=DOOR_TABLE, **options)
    return await start(allow_write=True, collection=DOOR_TABLE, **options)


@_door
async def test_door_replacement_preserves_other_documents(rig):  # noqa: F811 - rig is the imported fixture
    call = await _door_call(rig)
    await call('upsert', documents=_door_chunks('a', [0, 1]) + _door_chunks('b', [0]))

    await call('upsert', documents=_door_chunks('a', [0], content='replacement'))

    assert await _door_rows(call, 'a') == [(0, 'replacement 0')]
    assert await _door_rows(call, 'b') == [(0, 'original 0')]
    # A trashed object written again comes back live, and the upsert answer says it was in the trash
    await call('soft_delete', object_ids=['b'])
    assert (await call('upsert', documents=_door_chunks('b', [0], content='again'))).get('was_trashed') == ['b']
    assert await _door_rows(call, 'b') == [(0, 'again 0')]


@_door
async def test_door_keeps_every_flush_of_one_object(rig):  # noqa: F811 - rig is the imported fixture
    """An object written in flushes of 64 chunks keeps all of them; only chunk 0 starts it over (#1986).

    The door's upsert replaces only the objects whose chunk 0 the batch holds,
    as the engine-side driver did: a later flush adds to the object.
    """
    call = await _door_call(rig)
    for flush in (range(0, 64), range(64, 128), range(128, 153)):
        assert (await call('upsert', documents=_door_chunks('big', flush)))['success'] is True

    assert [chunk_id for chunk_id, _ in await _door_rows(call, 'big')] == list(range(153))

    await call('upsert', documents=_door_chunks('big', [0, 1], content='again'))
    assert await _door_rows(call, 'big') == [(0, 'again 0'), (1, 'again 1')]


@_door
async def test_door_get_tool_pages_past_one_hundred_chunks(rig):  # noqa: F811 - rig is the imported fixture
    """The tool cap leaves later chunks accessible. Repeated chunk ids are not sent: the upsert tool refuses them in one call."""
    call = await _door_call(rig)
    await call('upsert', documents=_door_chunks('a', list(reversed(range(205))), content='chunk'))

    chunks = []
    for offset, expected_size in [(0, 100), (100, 100), (200, 5), (205, 0)]:
        result = await call('get', object_id='a', offset=offset, limit=1000000)
        assert result['success'] is True
        assert len(result['chunks']) == expected_size
        assert (result['total'], result['offset'], result['has_more']) == (205, offset, offset + 100 < 205)
        chunks.extend(result['chunks'])

    assert [chunk['chunkId'] for chunk in chunks] == list(range(205))
    assert [chunk['content'] for chunk in chunks] == [f'chunk {i}' for i in range(205)]


@_door
async def test_door_objdir_tool_pages_past_one_thousand_paths(rig):  # noqa: F811 - rig is the imported fixture
    """Capped path listings have stable pages independent of insertion order."""
    call = await _door_call(rig)
    docs = []
    for i in reversed(range(1005)):
        docs.extend(_door_chunks(f'obj-{i:04d}', [0], parent=f'/path-{i:04d}'))
    assert (await call('upsert', documents=docs))['count'] == 1005

    paths = []
    for offset, expected_size in [(0, 1000), (1000, 5), (1005, 0)]:
        result = await call('objdir', offset=offset, limit=1000000)
        assert result['success'] is True
        assert len(result['paths']) == expected_size
        paths.extend(result['paths'].items())

    assert paths == [(f'/path-{i:04d}', f'obj-{i:04d}') for i in range(1005)]
