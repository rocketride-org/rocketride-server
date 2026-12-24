# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The database door end to end: a node's ``self.database`` to a real PostgreSQL and back.

Every piece is the real one but the task engine's binding records and the account layer (``test_service``'s
fakes) and the data channel's socket: rocketlib's ``NodeDatabase`` sends a channel command (``db.read``), it is
handed to the server's channel dispatch (``task_channel.handle``), the doors service decides
and runs it on a real ``DatabaseBackend`` on ``RR_TEST_PG_DSN``.

Live: ``RR_TEST_PG_DSN``; skipped without it.
"""

from __future__ import annotations

import asyncio
import datetime
import os
import threading
import uuid
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Iterator

import pytest

from ai.account.models import AccountInfo
from ai.doors import database as database_module
from ai.doors.backend import MAX_REPLY_BYTES, MAX_REQUEST_BYTES
from ai.doors.targets import Target, TargetResolver

from .test_service import FakeAccount, FakeEngine, _control

PG_DSN = os.environ.get('RR_TEST_PG_DSN')

pytestmark = [
    pytest.mark.skipif(not PG_DSN, reason='Set RR_TEST_PG_DSN to run the door end to end on PostgreSQL'),
    pytest.mark.live_pg,
]

#: The binding the node's door sends under: alice's, on engine e1.
BINDING = 'a1'

ALICE = AccountInfo(userId='alice', organization={'id': 'org-1', 'name': 'org-1', 'permissions': [], 'teams': []})


class _OrgResolver(TargetResolver):
    """Every org's target is the live database (one DSN for all of them)."""

    def __init__(self, dsn: str) -> None:
        super().__init__(environ={}, root=lambda: '.')
        self._dsn = dsn

    async def target_for(self, account: Any, scope: Any) -> Target:
        org = scope.org_id
        return Target(key=f'e2e:{org}', kind='org', owner_id=org, org_id=org, dialect='postgresql', url=self._dsn)


class _Client:
    """The channel's envelope builder, as the engine's connection object gives it."""

    @staticmethod
    def build_response(message, body=None):
        return {'success': True, 'body': body or {}}

    @staticmethod
    def build_error(message, text):
        return {'success': False, 'message': text}


class _Door:
    """The doors service on a loop of its own, and a node's ``NodeDatabase`` sending over the node channel."""

    def __init__(self, dsn: str) -> None:
        from ai.doors import channel  # noqa: F401 (registers the doors' channel commands)
        from ai.doors import service as service_module
        from ai.doors.database import DatabaseBackend
        from ai.doors.graph import GraphBackend
        from ai.doors.service import DoorsService
        from ai.doors.vector import VectorBackend
        from ai.modules.task.task_channel import ChannelStreams
        from rocketlib.doors import NodeDatabase, setNodeChannel

        engines = {'e1': FakeEngine()}
        engines['e1'].admit(BINDING, _control(), ALICE)
        self.loop = asyncio.new_event_loop()
        ready = threading.Event()

        def run() -> None:
            asyncio.set_event_loop(self.loop)
            self.service = DoorsService(
                engine_of=engines.get,
                account=FakeAccount(limits={}),
                resolver=_OrgResolver(dsn),
                backends={'database': DatabaseBackend, 'vector': VectorBackend, 'graph': GraphBackend},
            )
            service_module.install(self.service, self.loop)
            ready.set()
            self.loop.run_forever()

        self.thread = threading.Thread(target=run, name='doors-e2e', daemon=True)
        self.thread.start()
        assert ready.wait(30), 'the doors service did not start'
        self._service_module, self._set_channel = service_module, setNodeChannel
        self._engine = SimpleNamespace(id='task-e2e', engine_id='e1', streams=ChannelStreams())
        self.install()
        self.db = NodeDatabase(BINDING)

    def install(self) -> None:
        """Make this rig the process's node channel (the suite's conftest clears it between tests)."""
        self._set_channel(self.request)

    def request(self, command, arguments, data=None):
        """What the engine's data server does for a node's door (``node_request``): the request handed to the
        server's channel dispatch, and its answer or its refusal handed back.
        """
        from ai.modules.task.task_channel import handle

        message = {'command': command, 'arguments': {**(arguments or {}), 'data': data}}
        answering = handle(self._engine, _Client(), self._engine.streams, message, startup_open=False)
        response = asyncio.run_coroutine_threadsafe(answering, self.loop).result(90)
        if not response['success']:
            raise RuntimeError(response['message'])
        return dict(response['body']), (response.get('arguments') or {}).get('data')

    def close(self) -> None:
        """Close the door, give the process its own data channel back and stop the doors service."""
        self.db.close()
        self._set_channel(None)
        asyncio.run_coroutine_threadsafe(self.service.aclose(), self.loop).result(60)
        self._service_module.install(None)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(30)


@pytest.fixture(scope='module')
def rig() -> Iterator[_Door]:
    """The doors on the live database and a node's door through the real gateway, for the module."""
    made = _Door(PG_DSN or '')
    try:
        yield made
    finally:
        made.close()


@pytest.fixture
def db(rig: _Door) -> Any:
    """The node's ``self.database``, with the rig's channel and gateway in place for this test."""
    rig.install()
    if rig.db.in_transaction:
        rig.db.rollback()
    return rig.db


@pytest.fixture
def table(db: Any) -> Iterator[str]:
    """A table of this test's own, dropped after it."""
    name = f't_{uuid.uuid4().hex[:12]}'
    db.execute(f'CREATE TABLE {name} (id int PRIMARY KEY, body text, amount numeric, raw bytea, at timestamptz)')
    try:
        yield name
    finally:
        if db.in_transaction:
            db.rollback()
        db.execute(f'DROP TABLE IF EXISTS {name}')


def test_rows_written_and_read_come_back_as_the_python_values_that_went_in(db, table):
    from rocketlib.doors import DoorQueryError

    when = datetime.datetime(2026, 12, 15, 9, 30, tzinfo=datetime.timezone.utc)
    wrote = db.execute(
        f'INSERT INTO {table} (id, body, amount, raw, at) VALUES ($1, $2, $3, $4, $5)',
        [1, "it's $1 text", Decimal('12.50'), b'\x00\xff\n', when],
    )
    assert wrote['affected_rows'] == 1

    read = db.read(f'SELECT id, body, amount, raw, at FROM {table} WHERE id = $1', [1])
    assert read['columns'] == ['id', 'body', 'amount', 'raw', 'at']
    (row,) = read['rows']
    assert row['id'] == 1 and row['body'] == "it's $1 text" and row['amount'] == Decimal('12.50')
    assert bytes(row['raw']) == b'\x00\xff\n' and row['at'] == when

    # Rows as arrays, in column order; json and arrays come as the driver types them
    arrays = db.read('SELECT 1 AS n, \'{"k": [1, 2]}\'::jsonb AS doc, ARRAY[1, 2, 3] AS xs', row_mode='array')
    assert arrays['rows'] == [[1, {'k': [1, 2]}, [1, 2, 3]]]

    # The database's refusal reaches the node as a query failure, in the database's words
    with pytest.raises(DoorQueryError) as refused:
        db.execute(f'INSERT INTO {table} (id) VALUES ($1)', [1])
    assert refused.value.kind == 'query' and 'duplicate key' in str(refused.value)


def test_a_read_changes_nothing_and_an_execute_commits_by_itself(db, table):
    from rocketlib.doors import DoorError

    db.execute(f"INSERT INTO {table} (id, body) VALUES (1, 'kept')")
    # A write sent to read is refused, by the door's rules or by the read-only transaction: either way nothing changes
    with pytest.raises(DoorError):
        db.read(f"UPDATE {table} SET body = 'changed' RETURNING id")
    assert db.read(f'SELECT body FROM {table}')['rows'] == [{'body': 'kept'}]


def test_a_transaction_holds_its_writes_until_commit_and_a_rollback_drops_them(db, table):
    db.begin()
    assert db.in_transaction
    db.execute(f"INSERT INTO {table} (id, body) VALUES (1, 'pending')")
    # A read inside the transaction sees its writes
    assert db.read(f'SELECT count(*) AS n FROM {table}')['rows'] == [{'n': 1}]
    db.rollback()
    assert not db.in_transaction
    assert db.read(f'SELECT count(*) AS n FROM {table}')['rows'] == [{'n': 0}]

    db.begin()
    db.execute(f"INSERT INTO {table} (id, body) VALUES (2, 'stays')")
    db.commit()
    assert db.read(f'SELECT body FROM {table}')['rows'] == [{'body': 'stays'}]


def test_a_result_over_the_reply_limit_is_refused_in_words_and_nothing_is_returned(db):
    from rocketlib.doors import DoorQueryError

    # Under the limit: whole
    assert len(db.read(f"SELECT repeat('k', {MAX_REPLY_BYTES // 2}) AS v")['rows'][0]['v']) == MAX_REPLY_BYTES // 2
    # Over it: an overflow, naming the limit
    with pytest.raises(DoorQueryError) as refused:
        db.read(f"SELECT repeat('k', {MAX_REPLY_BYTES + 1}) AS v")
    assert refused.value.kind == 'overflow' and str(MAX_REPLY_BYTES) in str(refused.value)
    # And the door still answers
    assert db.read('SELECT 1 AS one')['rows'] == [{'one': 1}]


def test_a_request_of_several_mebibytes_is_written_and_one_past_the_limit_is_refused(db, table):
    from rocketlib.doors import DoorError

    # 3 MiB in one request, through the channel and the gateway: written whole (a request held 1 MiB before)
    body = 'k' * (3 * 1024 * 1024)
    db.execute(f'INSERT INTO {table} (id, body) VALUES ($1, $2)', [1, body])
    assert db.read(f'SELECT length(body) AS n FROM {table}')['rows'] == [{'n': len(body)}]
    # Past the request's limit: refused in words naming it, and nothing of it ran
    with pytest.raises(DoorError) as refused:
        db.execute(f'INSERT INTO {table} (id, body) VALUES ($1, $2)', [2, 'k' * MAX_REQUEST_BYTES])
    assert str(MAX_REQUEST_BYTES) in str(refused.value)
    assert db.read(f'SELECT count(*) AS n FROM {table}')['rows'] == [{'n': 1}]


def test_more_rows_than_asked_for_is_an_overflow_unless_the_read_asks_for_a_cut(db):
    from rocketlib.doors import DoorQueryError

    with pytest.raises(DoorQueryError) as refused:
        db.read('SELECT generate_series(1, 10) AS n', max_rows=3)
    assert refused.value.kind == 'overflow'
    cut = db.read('SELECT generate_series(1, 10) AS n', max_rows=3, cut=True)
    assert [row['n'] for row in cut['rows']] == [1, 2, 3]


def test_a_statement_past_the_time_limit_is_ended_by_the_database_and_answered_as_a_timeout(db, monkeypatch):
    from rocketlib.doors import DoorQueryError

    monkeypatch.setattr(database_module, 'OPERATION_SECONDS', 1.0)
    with pytest.raises(DoorQueryError) as late:
        db.read('SELECT pg_sleep(10)')
    assert late.value.kind == 'timeout'
    with pytest.raises(DoorQueryError) as late:
        db.execute('SELECT pg_sleep(10)')
    assert late.value.kind == 'timeout'
    # The handle is usable afterwards
    assert db.read('SELECT 1 AS one')['rows'] == [{'one': 1}]


def test_the_nodes_own_timeout_is_honoured_and_in_a_transaction_ends_it_with_nothing_committed(db, table):
    # Failing first: the node's "timeout" was not read (every statement had the 30 seconds), and a statement stopped
    # for time left the transaction open on the door, so the next statement ran and committed alone
    from rocketlib.doors import DoorQueryError

    with pytest.raises(DoorQueryError) as late:
        db.read('SELECT pg_sleep(10)', timeout=0.5)
    assert late.value.kind == 'timeout'

    db.begin()
    db.execute(f"INSERT INTO {table} (id, body) VALUES (1, 'pending')")
    with pytest.raises(DoorQueryError) as ended:
        db.execute('SELECT pg_sleep(10)', timeout=0.5)
    assert ended.value.kind == 'not_committed' and not db.in_transaction
    assert db.read(f'SELECT count(*) AS n FROM {table}')['rows'] == [{'n': 0}]


def test_explain_answers_whether_the_database_takes_the_statement_and_schema_lists_the_table(db, table):
    assert db.explain(f'SELECT id FROM {table}') == {'valid': True, 'error': None}
    planned = db.explain('SELECT nothing FROM no_such_table_here')
    assert planned['valid'] is False and 'no_such_table_here' in planned['error']

    schema = db.schema([table])
    assert [column['name'] for column in schema['tables'][table]] == ['id', 'body', 'amount', 'raw', 'at']


def test_the_database_door_has_no_cursor(db):
    assert not hasattr(db, 'cursor')


# ==== self.vector and self.graph, through the same chain =========================


def _chunk(object_id: str, chunk_id: int, content: str, embedding: Any, parent: str) -> Any:
    return {
        'objectId': object_id,
        'chunkId': chunk_id,
        'content': content,
        'embedding': embedding,
        'parent': parent,
        'nodeId': 'n1',
        'permissionId': 1,
        'isTable': False,
        'tableId': 0,
    }


def test_the_vector_door_writes_and_searches_a_collection_on_pgvector(rig):
    from rocketlib.doors import NodeVector

    rig.install()
    vec = NodeVector(BINDING)
    name = f'e2e_{uuid.uuid4().hex[:10]}'
    try:
        created = vec.ensure(name, dims=3, model='m')
        assert created['created'] is True and created['dims'] == 3
        chunks = [
            _chunk('a', 0, 'apple ', [1.0, 0.0, 0.0], '/p'),
            _chunk('a', 1, 'pie', [0.9, 0.1, 0.0], '/p'),
            _chunk('b', 0, 'banana', [0.0, 1.0, 0.0], '/q'),
        ]
        assert vec.upsert(name, chunks)['written'] == 3
        hits = vec.search(name, [1.0, 0.0, 0.0], limit=2)
        assert hits[0]['objectId'] == 'a' and 'score' in hits[0]
        nearest = vec.search(name, [0.0, 1.0, 0.0], limit=1, with_embeddings=True)
        assert nearest[0]['objectId'] == 'b' and nearest[0]['embedding'] == pytest.approx([0.0, 1.0, 0.0])
        assert {chunk['objectId'] for chunk in vec.keyword(name, 'banana')} == {'b'}
        assert vec.paths(name) == {'/p': 'a', '/q': 'b'}
        assert vec.render(name, 'a') == 'apple pie'

        # A transaction rolled back leaves nothing; one committed stays
        vec.begin()
        vec.upsert(name, [_chunk('c', 0, 'cherry', [0.0, 0.0, 1.0], '/r')])
        vec.rollback()
        assert {chunk['objectId'] for chunk in vec.get(name)} == {'a', 'b'}
        assert vec.delete(name, ['a']) == {'deleted': 2}
    finally:
        vec.drop(name)
        assert vec.info(name)['exists'] is False
        vec.close()


def test_the_graph_door_on_a_database_without_apache_age_is_refused_in_words(rig):
    # This database has no Apache AGE: the graph door says so and opens nothing. A database with AGE is
    # test_graph_end_to_end's (RR_TEST_AGE_DSN)
    from rocketlib.doors import DoorRefused, NodeGraph

    from ai.doors.graph import GRAPH_NEEDS_AGE, NO_AGE_EXTENSION

    rig.install()
    graph = NodeGraph(BINDING)
    try:
        with pytest.raises(DoorRefused) as refused:
            graph.graphs()
        assert str(refused.value) in (GRAPH_NEEDS_AGE, NO_AGE_EXTENSION)
    finally:
        graph.close()
