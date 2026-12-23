# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Live tests of the rocketride_vector agent tools through a running server's vector door (#2587).

The node no longer connects to a database: every operation is a call on the
instance's vector door, which the server's doors service runs against the
scope's database (pgvector with a broker, a SQLite file per owner without
one). So this drives the REAL chain end to end, the way an app reaches the
store through ``client.tool``:

    client.use() -> engine subprocess -> the node's Store on self.vector.scope(<scope>)
    -> vec.* over the server's doors service -> the server resolves the scope for
       the binding, authorizes it and runs the operation on that scope's database.

The pipeline uses the ``tools`` endpoint: a data-less source that hosts the
node on the control-plane tool channel, called with ``client.tool`` (no agent,
no LLM). Nothing here reads a database directly or holds a DSN: every check is
made through the node's own tools.

Opt-in (a run writes into the caller's and the org's vector databases on
the target server); the nodes:test bracket sets both for the server it starts:

    ROCKETRIDE_URI       the test server, named explicitly (no default)
    RR_TEST_LIVE_SERVER  1 to run these tests against it (ROCKETRIDE_APIKEY,
                         default MYAPIKEY, as nodes:test)
    RR_REQUIRE_DB_TESTS  when set, an unreachable server fails instead of skipping

The tables are fixed names, emptied through the tools before each test and
again after it (every scope a write-enabled pipeline used), so repeated runs
leave one empty collection per scope behind and nothing else.
"""

from __future__ import annotations

import math
import os
import uuid
from typing import Any, Dict, List

import pytest
import pytest_asyncio

# Opt-in: without an explicit server and the variable nothing here runs.
_ENABLED = bool(os.environ.get('ROCKETRIDE_URI')) and os.environ.get('RR_TEST_LIVE_SERVER') == '1'
_DB_TESTS_REQUIRED = bool(os.environ.get('RR_REQUIRE_DB_TESTS'))

#: The collection the tests share, and its width.
TABLE = 'rr_vec_tools_e2e'
DIMS = 8

#: The node's id in the pipeline.
NODE_ID = 'rrvector_1'

# One xdist worker runs every module that writes the shared live collections.
pytestmark = [
    pytest.mark.skipif(
        not _ENABLED,
        reason='set ROCKETRIDE_URI to a test server and RR_TEST_LIVE_SERVER=1 to run (the nodes:test bracket sets both)',
    ),
    pytest.mark.xdist_group('rocketride_pg_live'),
]


def _pipeline(
    *, allow_write: bool, expose_tools: bool = True, scope: str = '@org', collection: str = TABLE
) -> Dict[str, Any]:
    """
    A tools source hosting the vector node, configured for one test.

    Args:
        allow_write: The node's Allow writes through tools switch.
        expose_tools: The node's Expose as tools switch.
        scope: The node's Database scope word.
        collection: The node's Table (``test_vector_store_writes_live`` uses one of its own).

    Returns:
        The pipeline, with a project id of its own so no other run shares its control.
    """
    return {
        'schema': 2,
        'project_id': f'pr_rrvector_door_{uuid.uuid4().hex[:8]}',
        'source': 'tools_1',
        'components': [
            {'id': 'tools_1', 'provider': 'rocketride.tools', 'config': {}, 'input': []},
            {
                'id': NODE_ID,
                'provider': 'rocketride.rocketride_vector',
                'config': {
                    'collection': collection,
                    'similarity': 'cosine',
                    'scope': scope,
                    'expose_tools': expose_tools,
                    'allow_write': allow_write,
                },
                'input': [],
                'control': [{'classType': 'tool', 'from': 'tools_1'}],
            },
        ],
    }


def _unit_vec(seed: int) -> List[float]:
    """A deterministic unit vector of DIMS floats."""
    values = [math.sin(seed * 7.3 + index * 1.1) for index in range(DIMS)]
    norm = math.sqrt(sum(value * value for value in values))
    return [value / norm for value in values]


def _docs(names, dims: int = DIMS) -> List[Dict[str, Any]]:
    """Upsert documents with pre-computed embeddings, one per name, each under its own parent path."""
    return [
        {
            'content': f'document {name}',
            'object_id': f'obj-{name}',
            'metadata': {'parent': f'/{name}'},
            'embedding': _unit_vec(index)[:dims] if dims <= DIMS else _unit_vec(index) + [0.0] * (dims - DIMS),
            'embedding_model': 'test-model',
        }
        for index, name in enumerate(names, start=1)
    ]


@pytest_asyncio.fixture
async def rig():
    """
    A connected client and ``start(**pipeline options)``: a running pipeline's tool caller, emptied first.

    At the end, every collection a write-enabled pipeline used is emptied, then every pipeline
    started is terminated.
    """
    from rocketride import RocketRideClient

    # Step 1: the server, or a skip (a failure when the run requires it)
    uri = os.environ['ROCKETRIDE_URI']
    client = RocketRideClient(uri=uri, auth=os.getenv('ROCKETRIDE_APIKEY', 'MYAPIKEY'))
    try:
        await client.connect()
    except Exception as e:  # noqa: BLE001 - no server is a skip unless required
        if _DB_TESTS_REQUIRED:
            pytest.fail(f'RR_REQUIRE_DB_TESTS is set but no server answers at {uri}: {e}', pytrace=False)
        pytest.skip(f'no server at {uri}: {e}')

    tokens: List[str] = []
    # The scope and collection of every write-enabled pipeline: each is emptied again at the end
    written: List[Dict[str, str]] = []

    async def start(**options):
        """Start one pipeline and return ``call(tool, **input)`` for its vector node."""
        result = await client.use(pipeline=_pipeline(**options))
        token = result.get('token')
        assert token, f'client.use returned no token: {result}'
        tokens.append(token)
        if options.get('allow_write'):
            where = {'scope': options.get('scope', '@org'), 'collection': options.get('collection', TABLE)}
            if where not in written:
                written.append(where)

        async def call(tool: str, **input_args):
            return await client.tool(token=token, tool=tool, node_id=NODE_ID, input=input_args)

        return call

    async def empty(**options):
        """Delete every document of the scope's collection, active and in the trash, through the tools."""
        call = await start(allow_write=True, **options)
        for deleted in (False, True):
            # A page holds at most 1000 documents: delete page by page until none is left
            while True:
                listing = await call('list_documents', deleted=deleted, limit=1000)
                ids = [row['object_id'] for row in listing.get('documents', [])]
                if not ids:
                    break
                await call('delete', object_ids=ids)

    try:
        yield start, empty
    finally:
        # The documents a test wrote are deleted before its pipelines are terminated
        for where in list(written):
            try:
                await empty(**where)
            except Exception:  # noqa: BLE001 - best-effort teardown; the next run empties it first
                pass
        for token in tokens:
            try:
                await client.terminate(token)
            except Exception:  # noqa: BLE001 - best-effort teardown
                pass
        await client.disconnect()


@pytest.mark.asyncio
async def test_writes_are_refused_until_the_node_allows_them(rig):
    start, empty = rig
    await empty()
    call = await start(allow_write=False)

    # The write tools are not offered: the engine finds no handler for them
    with pytest.raises(Exception, match='No handler found for tool'):
        await call('upsert', documents=_docs(['a']))
    with pytest.raises(Exception, match='No handler found for tool'):
        await call('delete', object_ids=['obj-a'])
    with pytest.raises(Exception, match='No handler found for tool'):
        await call('purge', object_ids=['obj-a'])

    # Nothing was written: the collection holds no document
    stats = await call('stats')
    assert stats['success'] is True and stats['document_count'] == 0


@pytest.mark.asyncio
async def test_tools_round_trip_over_the_door(rig):
    start, empty = rig
    await empty()
    call = await start(allow_write=True)

    # upsert: three documents, distinct parent paths, pre-computed embeddings
    assert await call('upsert', documents=_docs(['a', 'b', 'c'])) == {'success': True, 'count': 3, 'skipped': 0}

    # stats: rows (the three documents plus the store's own control row), documents, model and width
    assert await call('stats') == {
        'success': True,
        'count': 4,
        'document_count': 3,
        'model': 'test-model',
        'vector_size': DIMS,
    }

    # objdir and list_documents
    assert (await call('objdir'))['paths'] == {'/a': 'obj-a', '/b': 'obj-b', '/c': 'obj-c'}
    assert (await call('objdir', parent='/b'))['paths'] == {'/b': 'obj-b'}
    listing = await call('list_documents', limit=2)
    assert [row['object_id'] for row in listing['documents']] == ['obj-a', 'obj-b']
    assert (listing['total'], listing['has_more']) == (3, True)

    # get: the chunks of one document
    fetched = await call('get', object_id='obj-b')
    assert fetched['success'] is True and fetched['total'] == 1
    assert fetched['chunks'][0]['content'] == 'document b'
    assert fetched['chunks'][0]['metadata']['parent'] == '/b'

    # soft_delete and restore
    assert (await call('soft_delete', object_ids=['obj-a']))['matched_chunks'] == 1
    assert 'soft-deleted' in (await call('get', object_id='obj-a'))['error']
    assert '/a' not in (await call('objdir'))['paths']
    assert (await call('restore', object_ids=['obj-a']))['matched_chunks'] == 1

    # purge: only what is still in the trash goes, and a restored document is named as kept
    await call('soft_delete', object_ids=['obj-a', 'obj-b'])
    await call('restore', object_ids=['obj-a'])
    purged = await call('purge', object_ids=['obj-a', 'obj-b'])
    assert purged == {'success': True, 'object_ids': ['obj-a', 'obj-b'], 'kept': ['obj-a']}
    assert (await call('get', object_id='obj-b'))['code'] == 'NOT_FOUND'

    # delete: gone from the counts and the listing, and get says so
    assert await call('delete', object_ids=['obj-c']) == {'success': True, 'deleted_count': 1, 'object_ids': ['obj-c']}
    stats = await call('stats')
    assert (stats['count'], stats['document_count']) == (2, 1)
    assert await call('get', object_id='obj-c') == {
        'success': False,
        'error': "get: no document with object_id 'obj-c'",
        'code': 'NOT_FOUND',
        'object_id': 'obj-c',
    }


@pytest.mark.asyncio
async def test_search_without_an_embedder_names_the_node(rig):
    start, empty = rig
    call = await start(allow_write=False)

    result = await call('search', query='anything')

    assert result['success'] is False
    assert 'rrvector' in result['error'] and 'embedding' in result['error']


@pytest.mark.asyncio
async def test_a_rejected_upsert_is_reported_and_the_tools_keep_working(rig):
    """One bad write must not take the node's tools down (#2587)."""
    start, empty = rig
    await empty()
    call = await start(allow_write=True)
    assert (await call('upsert', documents=_docs(['a'])))['count'] == 1

    rejected = await call('upsert', documents=_docs(['a'], dims=DIMS + 2))

    assert rejected['success'] is False and 'vector size' in rejected['error']
    # The previous version of obj-a is still there, and the next calls run
    assert (await call('stats'))['count'] == 2  # obj-a and the control row
    assert (await call('objdir'))['paths'] == {'/a': 'obj-a'}
    assert len((await call('get', object_id='obj-a'))['chunks']) == 1
    assert (await call('upsert', documents=_docs(['a'])))['count'] == 1
    assert (await call('stats'))['count'] == 2


@pytest.mark.asyncio
async def test_objdir_collapses_documents_that_share_a_parent(rig):
    # The listing contract every store driver shares: a map keyed by parent
    # path, one object id per key; list_documents lists them all.
    start, empty = rig
    await empty()
    call = await start(allow_write=True)
    docs = _docs(['x', 'y'])
    for doc in docs:
        doc['metadata'] = {'parent': '/shared'}

    assert (await call('upsert', documents=docs))['count'] == 2

    assert list((await call('objdir'))['paths']) == ['/shared']
    assert (await call('list_documents'))['total'] == 2


@pytest.mark.asyncio
async def test_each_scope_is_its_own_database(rig):
    """
    The config's scope reaches the door: a write through the caller's own scope (@me) is not in the org's.

    The caller's own is @me, never an empty scope: the three RocketRide database nodes read an empty scope as
    @org, which is the database every older pipeline meant by it, so an empty scope is the org's database.
    """
    start, empty = rig
    await empty(scope='@me')
    await empty(scope='@org')
    own = await start(allow_write=True, scope='@me')
    org = await start(allow_write=True, scope='@org')

    assert (await own('upsert', documents=_docs(['mine'])))['count'] == 1

    assert (await own('objdir'))['paths'] == {'/mine': 'obj-mine'}
    assert (await org('objdir'))['paths'] == {}
    await own('delete', object_ids=['obj-mine'])
