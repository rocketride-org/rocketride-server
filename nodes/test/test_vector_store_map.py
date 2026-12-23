# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The ``sample`` and ``project`` tools on the stores that offer them.

rocketride_vector runs on the server's real vector door with its SQLite backend and, with RR_TEST_PG_DSN,
its Postgres one; store_postgres runs on that database too. The tools, the drivers, the door's client class
and the SQL are real; only the request between the door's client and the server is a direct call.
"""

import importlib.util
import json
import os
import sys
import threading
import types
from pathlib import Path
from uuid import uuid4

import numpy as np
import pytest

from ai.common.schema import Doc, DocMetadata
from ai.common.store import vector_map

_NODES = Path(__file__).resolve().parents[1] / 'src/nodes'
_DSN = os.environ.get('RR_TEST_PG_DSN')

# One xdist worker runs every module that creates tables in the RR_TEST_PG_DSN database.
pytestmark = pytest.mark.xdist_group('rocketride_pg_live')


def _load(monkeypatch, node, *names):
    """Load a node's modules from source as ``nodes.<node>.<name>``; return the last."""
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=lambda *args, **kwargs: None))
    package = types.ModuleType(f'nodes.{node}')
    package.__path__ = [str(_NODES / node)]
    monkeypatch.setitem(sys.modules, package.__name__, package)
    for name in names:
        spec = importlib.util.spec_from_file_location(f'nodes.{node}.{name}', _NODES / node / f'{name}.py')
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, spec.name, module)
        spec.loader.exec_module(module)
    return module


def _door_client(backend):
    """The node's door client, its requests answered by ``backend`` as the server's listener would."""
    from ai.doors.backend import DoorQueryFailure, DoorRefusal
    from rocketlib import DoorQueryError, DoorRefused
    from rocketlib.doors import NodeVector

    door = NodeVector.__new__(NodeVector)

    def call(op, **arguments):
        """Answer one request; the arguments and the reply cross as JSON."""
        try:
            body, _ = backend.call(op, json.loads(json.dumps(arguments)), None)
        except DoorRefusal as e:
            raise DoorRefused(str(e)) from None
        except DoorQueryFailure as e:
            raise DoorQueryError(str(e), e.kind) from None
        return json.loads(json.dumps(body))

    door._call = call
    return door


@pytest.fixture(params=['door-sqlite', 'door-postgres', 'store_postgres'])
def store(request, monkeypatch, tmp_path):
    """A driver on a collection that does not exist yet; ``store.execute`` runs SQL past it."""
    postgres = request.param != 'door-sqlite'
    if postgres and not _DSN:
        pytest.skip('Set RR_TEST_PG_DSN to a pgvector test database')
    table = 'rr_map_test_' + uuid4().hex
    config = {'collection': table, 'score': 0.0, 'similarity': 'cosine', 'hnsw_m': 16, 'hnsw_ef_construction': 64}
    if postgres:
        import psycopg2

        raw = psycopg2.connect(_DSN)
        raw.autocommit = True

    if request.param == 'store_postgres':
        from pgvector.psycopg2 import register_vector

        module = _load(monkeypatch, 'store_postgres', 'IGlobal', 'postgres')
        client = psycopg2.connect(_DSN)
        client.autocommit = True
        register_vector(client)
        login = types.SimpleNamespace(connect=lambda: client, params={}, dsn=_DSN)
        driver = module.Store.__new__(module.Store)
        module.PgVectorStoreBase.__init__(driver, 'postgres', config, {})
        driver.collection, driver.client, driver.similarity, driver.login = table, client, 'cosine', login
    else:
        from ai.doors.backend import Target
        from ai.doors.vector import VectorBackend

        path = tmp_path / 'vector.sqlite'
        url = _DSN if postgres else f'sqlite:///{path.as_posix()}'
        dialect = 'postgresql' if postgres else 'sqlite'
        backend = VectorBackend(Target(key='t', kind='user', owner_id='o', org_id='o', dialect=dialect, url=url))
        module = _load(monkeypatch, 'rocketride_vector', 'IValidator', 'rocketride_vector')
        driver = module.Store(_door_client(backend), config)
        if not postgres:
            import sqlite3

            raw = sqlite3.connect(path, isolation_level=None)

    driver.on_postgres = postgres
    driver.execute = lambda sql: raw.cursor().execute(sql.format(table=table))
    yield driver
    if request.param == 'store_postgres':
        client.close()
    else:
        backend.close()
    if postgres:
        driver.execute('DROP TABLE IF EXISTS {table}')
    raw.close()


def _doc(object_id, chunk_id, vector, parent='/p'):
    """Build one embedded chunk with a text no answer may carry."""
    return Doc(
        page_content='SECRET TEXT',
        metadata=DocMetadata(objectId=object_id, chunkId=chunk_id, parent=parent, isDeleted=False),
        embedding=[float(value) for value in vector],
        embedding_model='test-model',
    )


def _clusters(count=60, dims=8):
    """Two groups of chunks far apart in one direction, spread a little in the others."""
    noise = np.random.default_rng(7).normal(scale=0.05, size=(count, dims))
    noise[:, 0] += np.where(np.arange(count) % 2, 3.0, -3.0)
    return [_doc(f'd{i // 3}', i % 3, noise[i], '/odd' if i % 2 else '/even') for i in range(count)]


def _tools(store, **settings):
    """The store tools on the driver, as a node serves them."""
    from ai.common.store.store_instance_base import StoreInstanceBase

    tool = StoreInstanceBase.__new__(StoreInstanceBase)
    tool.IGlobal = types.SimpleNamespace(
        store=store, _stores={}, store_for=lambda settings: store, embed_query=None, embed_model_name=None
    )
    tool._settings = {'serverName': 'rrvector', 'expose_tools': True, 'allow_write': False, **settings}
    return tool


def _key(row):
    """Name the chunk of a row."""
    return row['object_id'], row['chunk_id']


def test_a_seed_draws_one_sample_and_another_seed_another(store):
    """The same chunks in the same order each time, all of them live and distinct."""
    docs = _clusters()
    store.addChunks(docs)
    tools = _tools(store)
    first = tools.sample({'limit': 10})
    assert (first['success'], first['total'], first['seed'], len(first['chunks'])) == (True, 60, 0, 10)
    assert tools.sample({'limit': 10, 'seed': 0}) == first
    assert tools.sample({'limit': 10, 'seed': 1})['chunks'] != first['chunks']
    everything = tools.sample({})['chunks']
    parents = {(doc.metadata.objectId, doc.metadata.chunkId): doc.metadata.parent for doc in docs}
    assert {_key(row): row['parent'] for row in everything} == parents
    # A smaller sample is the start of a larger one
    assert everything[:10] == first['chunks']


def test_a_chunk_keeps_its_place_when_others_come_and_when_it_is_written_again(store):
    """The place depends on the chunk's own key, so a growing collection changes the sample a little at a time."""
    store.addChunks(_clusters())
    tools = _tools(store)
    before = [_key(row) for row in tools.sample({})['chunks']]
    store.addChunks([_doc('new', 0, [1.0] * 8)] + _clusters()[:3])
    assert [_key(row) for row in tools.sample({})['chunks'] if row['object_id'] != 'new'] == before


def test_only_live_chunks_of_exactly_the_parent_are_drawn(store):
    """Neither the trash, nor another path that starts the same, nor the setup record."""
    store.addChunks([_doc(o, 0, [i, 1, 0], p) for i, (o, p) in enumerate([('a', '/x'), ('b', '/x/y'), ('c', '/x')])])
    store.markDeleted(['c'])
    # The setup record is marked deleted too, but it is left out by its name
    store.execute("UPDATE {table} SET isDeleted = FALSE WHERE objectId = 'schema'")
    answer = _tools(store).sample({'parent': '/x'})
    assert (answer['chunks'], answer['total']) == ([{'object_id': 'a', 'chunk_id': 0, 'parent': '/x'}], 1)
    assert {row['object_id'] for row in _tools(store).sample({})['chunks']} == {'a', 'b'}


def test_a_map_has_only_live_chunks_of_exactly_the_parent(store):
    """What the sample leaves out, ``project`` neither shows nor lets change the map."""
    docs = [_doc(f'd{i}', 0, [i, i * i, 1], '/x') for i in range(4)]
    store.addChunks(docs)
    before = _tools(store).project({'parent': '/x'})
    store.addChunks(
        [_doc('gone', 0, [9, 9, 9], '/x'), _doc('below', 0, [8, 0, 5], '/x/y'), _doc('other', 0, [7, 1, 1])]
    )
    store.markDeleted(['gone'])
    after = _tools(store).project({'parent': '/x'})
    assert after == before and {point['object_id'] for point in after['points']} == {'d0', 'd1', 'd2', 'd3'}
    assert {point['object_id'] for point in _tools(store).project({})['points']} == {
        *('d0', 'd1', 'd2', 'd3'),
        *('below', 'other'),
    }


def test_the_map_keeps_groups_apart_and_repeats(store):
    """Two groups land on two sides of the first axis, and the same call gives the same numbers."""
    docs = _clusters()
    store.addChunks(docs)
    tools = _tools(store)
    answer = tools.project({})
    assert (answer['success'], answer['total'], answer['sampled'], answer['skipped']) == (True, 60, 60, 0)
    assert answer['explained'] > 0.9
    sides = {
        parent: {point['x'] > 0 for point in answer['points'] if point['parent'] == parent}
        for parent in ('/odd', '/even')
    }
    assert [len(side) for side in sides.values()] == [1, 1] and sides['/odd'] != sides['/even']
    assert all(abs(point[axis]) <= 1 for point in answer['points'] for axis in 'xy')
    assert tools.project({}) == answer
    # The points are the sample's chunks, in its order
    assert [_key(point) for point in answer['points']] == [_key(row) for row in tools.sample({})['chunks']]


def test_no_answer_carries_a_text_or_a_vector(store):
    """Only names and two numbers per chunk."""
    store.addChunks(_clusters())
    tools = _tools(store)
    sample, points = tools.sample({}), tools.project({})
    assert 'SECRET' not in json.dumps([sample, points])
    assert {frozenset(row) for row in sample['chunks']} == {frozenset({'object_id', 'chunk_id', 'parent'})}
    assert {frozenset(row) for row in points['points']} == {frozenset({'object_id', 'chunk_id', 'parent', 'x', 'y'})}
    assert set(points) == {'success', 'points', 'total', 'sampled', 'skipped', 'explained', 'seed'}


def test_nothing_is_written(store):
    """Both tools answer while writes are off, and leave the table as it is."""
    store.addChunks(_clusters())
    counts = store.count_documents(), store.countDocuments(), store.countDocuments(deleted=True)
    tools = _tools(store, allow_write=False)
    assert {'sample', 'project'} <= set(tools._collect_tool_methods())
    assert tools.sample({})['success'] and tools.project({})['success']
    assert (store.count_documents(), store.countDocuments(), store.countDocuments(deleted=True)) == counts


def test_chunks_that_make_no_map_are_answered_with_a_sentence(store):
    """No collection, too few chunks, and chunks that are all the same."""
    tools = _tools(store)
    assert tools.sample({}) == {'success': True, 'chunks': [], 'total': 0, 'seed': 0}
    refused = tools.project({})
    assert refused['success'] is False and 'does not exist yet' in refused['error']
    store.addChunks([_doc('a', 0, [1, 0, 0]), _doc('a', 1, [0, 1, 0])])
    few = tools.project({})
    assert few['error'] == 'project: a map needs at least 3 chunks with a vector; the sample holds 2'
    store.addChunks([_doc(o, 0, [1, 0, 0]) for o in 'abcd'])
    same = tools.project({})
    assert same['error'].startswith('project: the 4 chunks a map would be drawn from all have the same vector')
    store.addChunks([_doc(o, 0, [0, 0, 0]) for o in 'abcd'])
    assert tools.project({})['error'] == same['error']
    # One zero vector among others is a point like any other, and one line has no second axis
    store.addChunks([_doc('a', 0, [2, 0, 0]), _doc('b', 0, [4, 0, 0])])
    line = tools.project({})
    assert (line['skipped'], line['explained'], {point['y'] for point in line['points']}) == (0, 1.0, {0.0})


def test_a_row_without_a_usable_vector_is_left_out_and_counted(store):
    """A NULL in either database, and in SQLite, whose column takes any width, a vector of another one."""
    store.addChunks(_clusters())
    store.execute("UPDATE {table} SET embedding = NULL WHERE objectId = 'd0'")
    if not store.on_postgres:
        store.execute("UPDATE {table} SET embedding = x'0000803f' WHERE objectId = 'd1'")
        store.execute("UPDATE {table} SET embedding = x'00' WHERE objectId = 'd2'")
        store.execute("UPDATE {table} SET embedding = x'" + '0000c07f' * 8 + "' WHERE objectId = 'd3'")  # NaN
    gone = 3 if store.on_postgres else 12
    answer = _tools(store).project({})
    assert (len(answer['points']), answer['skipped'], answer['sampled']) == (60 - gone, gone, 60)


def test_wide_vectors_are_sampled_less(store, monkeypatch):
    """The work of one map is bounded by the values it reads, and the answer says how many chunks that was."""
    store.addChunks(_clusters())
    monkeypatch.setattr(vector_map, 'MAX_VALUES', 8 * 25)
    answer = _tools(store).project({})
    assert (len(answer['points']), answer['sampled'], answer['total']) == (25, 25, 60)


def test_the_rest_of_a_large_sample_is_placed_on_the_axes_of_its_start(store, monkeypatch):
    """Fitting and reading in parts changes no count and keeps the groups apart."""
    store.addChunks(_clusters())
    monkeypatch.setattr(vector_map, 'FIT_CHUNKS', 20)
    monkeypatch.setattr(vector_map, 'BATCH_VALUES', 8 * 7)
    answer = _tools(store).project({})
    assert len(answer['points']) == 60
    assert len({(point['parent'], point['x'] > 0) for point in answer['points']}) == 2


def test_a_reply_that_does_not_fit_is_refused_with_a_sentence(store):
    """Long names can outgrow the door's 1 MiB reply; store_postgres has no such reply."""
    parent = '/' + 'x' * 30000
    store.addChunks([_doc(f'd{i}', 0, [i, i % 5, 1], parent) for i in range(40)])
    answer = _tools(store).project({})
    if hasattr(store, 'door'):
        assert answer['success'] is False and 'a smaller limit' in answer['error']
        assert _tools(store).project({'limit': 10})['success'] is True
    else:
        assert len(answer['points']) == 40


def test_a_database_that_takes_too_long_is_answered_with_a_sentence(store, monkeypatch):
    """The statement is cancelled, here while it waits for a lock, and the connection works afterwards."""
    if not store.on_postgres:
        pytest.skip('SQLite holds no lock a reader waits for')
    from ai.doors import vector

    store.addChunks(_clusters())
    tools = _tools(store)
    with monkeypatch.context() as patched:
        patched.setattr(vector, 'OPERATION_SECONDS', 0.2)
        patched.setattr(vector_map, 'STATEMENT_SECONDS', 0.2)
        store.execute('BEGIN')
        store.execute('LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE')
        # Without a time limit the calls would wait for ever: the lock goes after 5 seconds, and they succeed
        unlock = threading.Timer(5, store.execute, ('ROLLBACK',))
        unlock.start()
        answers = [tools.sample({}), tools.project({})]
        unlock.cancel()
        store.execute('ROLLBACK')
    assert all(answer['success'] is False and '0.2 seconds' in answer['error'] for answer in answers)
    assert tools.project({})['success'] is True


@pytest.mark.parametrize('tool', ['sample', 'project', 'purge'])
def test_an_older_server_is_refused_with_a_sentence(monkeypatch, tool):
    """Its channel has no such command and answers before any door does; the engine raises that as a ChannelError."""
    import asyncio

    from ai.doors import channel  # noqa: F401 - registers the doors' commands
    from ai.modules.data.channel import ChannelError
    from ai.modules.task import task_channel
    from rocketlib import DoorError
    from rocketlib.doors import NodeVector, setNodeChannel

    newer = {'vec.sample', 'vec.project', 'vec.purge'}
    assert newer <= set(task_channel._commands)
    older = {name: run for name, run in task_channel._commands.items() if name not in newer}
    monkeypatch.setattr(task_channel, '_commands', older)
    client = types.SimpleNamespace(build_error=lambda message, text: {'success': False, 'message': text})

    def request(command, arguments, data):
        """What the engine sends: the door opens, everything else goes to the server's real dispatch."""
        if command == 'door.open':
            return {'handle': 'h', 'dialect': 'postgresql', 'inTransaction': False}, None
        message = {'command': command, 'arguments': arguments}
        handling = task_channel.handle(types.SimpleNamespace(id='t'), client, None, message, startup_open=False)
        raise ChannelError(command, asyncio.run(handling)['message'])

    module = _load(monkeypatch, 'rocketride_vector', 'IValidator', 'rocketride_vector')
    config = {'collection': 'docs', 'score': 0.0, 'similarity': 'cosine', 'hnsw_m': 16, 'hnsw_ef_construction': 64}
    store = module.Store(NodeVector('binding'), config)
    call = getattr(_tools(store, allow_write=True), tool)
    setNodeChannel(request)
    try:
        answer = call({'object_ids': ['a']})
    finally:
        setNodeChannel(None)
    sentence = 'the server this pipeline runs on is too old for it; update the server'
    assert answer == {'success': False, 'error': f'{tool}: {sentence}'}
    # Any other failure of the channel is a fault, not an answer
    store.door = types.SimpleNamespace(sample=_broken, project=_broken, purge=_broken)
    with pytest.raises(DoorError, match='closed'):
        call({'object_ids': ['a']})


def _broken(*args, **kwargs):
    """Fail as a door does whose channel went away."""
    from rocketlib import DoorError

    raise DoorError('closed')


def test_the_server_computes_a_few_maps_at_a_time_and_refuses_one_more(store):
    """All callers share the server process; the one refused can ask again, and a failed map frees its place."""
    if not hasattr(store, 'door'):
        pytest.skip('store_postgres computes in its own node')
    from ai.doors import vector

    tools = _tools(store)
    for _ in range(vector.MAX_MAPS + 1):
        assert 'does not exist yet' in tools.project({})['error']
    store.addChunks(_clusters())
    held = [vector._MAPS.acquire(blocking=False) for _ in range(vector.MAX_MAPS)]
    try:
        assert all(held)
        answer = tools.project({})
        assert answer['success'] is False and 'try again in a few seconds' in answer['error']
        assert tools.sample({})['success'] is True
    finally:
        for _ in held:
            vector._MAPS.release()
    assert tools.project({})['success'] is True
