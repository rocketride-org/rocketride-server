# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Live tests of the rocketride_sql agent tools through a running server's database door.

The node holds no connection and no DSN: every statement is a call on the
instance's database door, which the server's doors service runs against the
scope's database (PostgreSQL with a broker, a SQLite file per owner without
one). So this drives the real chain end to end, as an app reaches the
database through ``client.tool``:

    client.use() -> engine subprocess -> the node's session on self.database.scope(<scope>)
    -> db.* over the task's connection to the server -> the server resolves the scope
       for the binding, authorizes it and runs the statement on that scope's database.

It is the SQL twin of ``test_rocketride_vector_tools_live``, and like it builds
from nodes the node image holds, so it also runs with every task in a container
(``--runtime=docker``, ``container:test``): the one proof that ``self.database``
answers from a task there. The pipeline uses the ``tools`` endpoint: a
data-less source that hosts the node on the control-plane tool channel, called
with ``client.tool`` (no agent, no LLM: only the raw ``execute`` tool, ``dialect``
and ``begin`` are called). One test holds transactions on pipes of their own
(``client.database.transaction``) until the server takes the idle pipes back; it
is marked ``full`` for its wait.

Opt-in (a run writes into the caller's and the org's databases on the target
server); the nodes:test bracket sets both for the server it starts:

    ROCKETRIDE_URI       the test server, named explicitly (no default)
    RR_TEST_LIVE_SERVER  1 to run these tests against it (ROCKETRIDE_APIKEY,
                         default MYAPIKEY, as nodes:test)
    RR_REQUIRE_DB_TESTS  when set, an unreachable server fails instead of skipping

The table is a fixed name, dropped through the tool before each test and again
after it in every scope a test wrote, so a run leaves nothing behind.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from typing import Any, Dict, List

import pytest
import pytest_asyncio

# Opt-in: without an explicit server and the variable nothing here runs.
_ENABLED = bool(os.environ.get('ROCKETRIDE_URI')) and os.environ.get('RR_TEST_LIVE_SERVER') == '1'
_DB_TESTS_REQUIRED = bool(os.environ.get('RR_REQUIRE_DB_TESTS'))

#: The table the tests share.
TABLE = 'rr_sql_tools_e2e'

#: The node's id in the pipeline.
NODE_ID = 'rrsql_1'

#: Long enough for the server to take an idle pipe back: 60 s idle, found by a sweep that runs every 30 s
#: (``CONST_DATA_PIPE_TIMEOUT``, ``CONST_DATA_SHUTDOWN_TIMEOUT``), and room for a slow machine.
REAPED_AFTER = 100

# One xdist worker runs this module: its tests share one table per scope.
pytestmark = [
    pytest.mark.skipif(
        not _ENABLED,
        reason='set ROCKETRIDE_URI to a test server and RR_TEST_LIVE_SERVER=1 to run (the nodes:test bracket sets both)',
    ),
    pytest.mark.xdist_group('rocketride_sql_live'),
]


def _pipeline(*, allow_execute: bool = True, scope: str = '@org') -> Dict[str, Any]:
    """
    A tools source hosting the SQL node, configured for one test.

    Args:
        allow_execute: The node's Allow raw SQL switch.
        scope: The node's Database scope word.

    Returns:
        The pipeline, with a project id of its own so no other run shares its control.
    """
    return {
        'schema': 2,
        'project_id': f'pr_rrsql_door_{uuid.uuid4().hex[:8]}',
        'source': 'tools_1',
        'components': [
            {'id': 'tools_1', 'provider': 'rocketride.tools', 'config': {}, 'input': []},
            {
                'id': NODE_ID,
                'provider': 'rocketride.rocketride_sql',
                'config': {'scope': scope, 'allow_execute': allow_execute},
                'input': [],
                'control': [{'classType': 'tool', 'from': 'tools_1'}],
            },
        ],
    }


@pytest_asyncio.fixture
async def rig():
    """
    A connected client and ``start(**pipeline options)``: a running pipeline's tool caller.

    At the end the table is dropped in every scope a pipeline was started for, then every
    pipeline started is terminated.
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
    scopes: List[str] = []

    async def start(**options):
        """Start one pipeline and return ``call(tool, **input)`` for its SQL node."""
        result = await client.use(pipeline=_pipeline(**options))
        token = result.get('token')
        assert token, f'client.use returned no token: {result}'
        tokens.append(token)
        scope = options.get('scope', '@org')
        if scope not in scopes:
            scopes.append(scope)

        async def call(tool: str, **input_args):
            return await client.tool(token=token, tool=tool, node_id=NODE_ID, input=input_args)

        return call

    async def fresh(scope: str = '@org'):
        """Drop the scope's table and return a caller on a pipeline that may run raw SQL."""
        call = await start(scope=scope)
        await call('execute', sql=f'DROP TABLE IF EXISTS {TABLE}')
        return call

    try:
        yield start, fresh
    finally:
        # The table a test made is dropped before its pipelines are terminated
        for scope in list(scopes):
            try:
                await (await start(scope=scope))('execute', sql=f'DROP TABLE IF EXISTS {TABLE}')
            except Exception:  # noqa: BLE001 - best-effort teardown; the next run drops it first
                pass
        for token in tokens:
            try:
                await client.terminate(token)
            except Exception:  # noqa: BLE001 - best-effort teardown
                pass
        await client.disconnect()


async def _names(call) -> List[str]:
    """The names in the table, in order."""
    result = await call('execute', sql=f'SELECT name FROM {TABLE} ORDER BY id')
    return [row['name'] for row in result['rows']]


@pytest.mark.asyncio
async def test_the_dialect_is_the_doors(rig):
    start, _ = rig
    call = await start()

    # Asked of the server through the door: the node itself knows no database
    answer = await call('dialect')
    assert answer['dialect'] in ('postgres', 'sqlite'), answer


@pytest.mark.asyncio
async def test_raw_sql_is_refused_until_the_node_allows_it(rig):
    start, fresh = rig
    await fresh()
    call = await start(allow_execute=False)

    with pytest.raises(Exception, match='execute tool is disabled'):
        await call('execute', sql=f'CREATE TABLE {TABLE} (id INTEGER PRIMARY KEY, name TEXT)')

    # Nothing was made: a pipeline that may run raw SQL finds no such table
    allowed = await start()
    with pytest.raises(Exception):  # noqa: B017, PT011 - the database's own sentence, which differs by dialect
        await allowed('execute', sql=f'SELECT name FROM {TABLE}')


@pytest.mark.asyncio
async def test_statements_round_trip_over_the_door(rig):
    _, fresh = rig
    call = await fresh()

    await call('execute', sql=f'CREATE TABLE {TABLE} (id INTEGER PRIMARY KEY, name TEXT)')
    written = await call('execute', sql=f'INSERT INTO {TABLE} (id, name) VALUES ($1, $2)', params=[1, 'ada'])
    assert written['affected_rows'] == 1, written
    await call('execute', sql=f'INSERT INTO {TABLE} (id, name) VALUES ($1, $2)', params=[2, 'grace'])

    # Rows come back as objects by default, and as positional lists when asked
    rows = await call('execute', sql=f'SELECT id, name FROM {TABLE} WHERE id >= $1 ORDER BY id', params=[1])
    assert rows['rows'] == [{'id': 1, 'name': 'ada'}, {'id': 2, 'name': 'grace'}], rows
    listed = await call('execute', sql=f'SELECT id, name FROM {TABLE} ORDER BY id', row_mode='array')
    assert listed['rows'] == [[1, 'ada'], [2, 'grace']], listed

    # A second pipeline of the same scope reaches the same database
    other = await rig[0]()
    assert await _names(other) == ['ada', 'grace']


@pytest.mark.asyncio
async def test_a_standalone_tool_call_holds_no_transaction(rig):
    _, fresh = rig
    call = await fresh()
    await call('execute', sql=f'CREATE TABLE {TABLE} (id INTEGER PRIMARY KEY, name TEXT)')

    # A transaction lives on the pipe it began on, and a client.tool call has no pipe of its own: begin is
    # refused in words, where it would otherwise end with the call and leave the next statement outside it
    with pytest.raises(Exception, match='begin needs an open pipe'):
        await call('begin')

    # Each statement is a unit of its own, committed as it returns
    await call('execute', sql=f'INSERT INTO {TABLE} (id, name) VALUES ($1, $2)', params=[1, 'kept'])
    assert await _names(call) == ['kept']


@pytest.mark.asyncio
async def test_a_failed_statement_is_reported_and_the_tools_keep_working(rig):
    _, fresh = rig
    call = await fresh()
    await call('execute', sql=f'CREATE TABLE {TABLE} (id INTEGER PRIMARY KEY, name TEXT)')
    await call('execute', sql=f'INSERT INTO {TABLE} (id, name) VALUES ($1, $2)', params=[1, 'ada'])

    # The same key again: the database refuses it, and the caller is told
    with pytest.raises(Exception):  # noqa: B017, PT011 - the database's own sentence, which differs by dialect
        await call('execute', sql=f'INSERT INTO {TABLE} (id, name) VALUES ($1, $2)', params=[1, 'again'])

    # The door is still usable, and the refused row was not written
    assert await _names(call) == ['ada']


@pytest.mark.asyncio
async def test_the_callers_own_database_is_not_the_orgs(rig):
    _, fresh = rig
    org = await fresh('@org')
    mine = await fresh('@me')

    for call, name in ((org, 'org row'), (mine, 'my row')):
        await call('execute', sql=f'CREATE TABLE {TABLE} (id INTEGER PRIMARY KEY, name TEXT)')
        await call('execute', sql=f'INSERT INTO {TABLE} (id, name) VALUES ($1, $2)', params=[1, name])

    # One table name, two databases: each scope reads only what was written in it
    assert await _names(org) == ['org row']
    assert await _names(mine) == ['my row']


@pytest.mark.full
@pytest.mark.asyncio
async def test_a_late_call_on_a_transaction_the_server_took_back_says_so(rig):
    """A real engine reaps the idle pipes: a late call is answered PIPE_RECLAIMED, also once the slot is reused."""
    from rocketride import RocketRideClient
    from rocketride.core.exceptions import PipeException

    # Step 1: a table with one committed row, on a pipeline whose token the transactions use
    start, fresh = rig
    call = await fresh('@me')
    await call('execute', sql=f'CREATE TABLE {TABLE} (id INTEGER PRIMARY KEY, name TEXT)')
    await call('execute', sql=f'INSERT INTO {TABLE} (id, name) VALUES ($1, $2)', params=[1, 'kept'])

    client = RocketRideClient(uri=os.environ['ROCKETRIDE_URI'], auth=os.getenv('ROCKETRIDE_APIKEY', 'MYAPIKEY'))
    await client.connect()
    token = ''
    try:
        token = (await client.use(pipeline=_pipeline(scope='@me')))['token']

        # Step 2: a block writes, goes quiet until the server takes its pipe back, swallows the error of its late
        # statement and ends normally: the block raises it, since the row it wrote was rolled back
        went_on = False
        with pytest.raises(PipeException) as at_exit:
            async with await client.database.transaction(token=token, node_id=NODE_ID) as writer:
                await writer.query(sql=f'INSERT INTO {TABLE} (id, name) VALUES ($1, $2)', params=[2, 'lost'])
                quiet = await client.database.transaction(token=token, node_id=NODE_ID)
                await asyncio.sleep(REAPED_AFTER)
                with pytest.raises(PipeException) as late:
                    await writer.query(sql=f'SELECT name FROM {TABLE}')
                assert late.value.code == 'PIPE_RECLAIMED', late.value
                went_on = True
        assert went_on
        assert at_exit.value.code == 'PIPE_RECLAIMED'
        assert await _names(call) == ['kept']

        # Step 3: new transactions take the freed slots; the other late handle hears the same, not their answers
        later = [await client.database.transaction(token=token, node_id=NODE_ID) for _ in range(2)]
        assert quiet._pipe.pipe_id in [tx._pipe.pipe_id for tx in later], 'no new transaction took the slot'
        with pytest.raises(PipeException) as reused:
            await quiet.commit()
        assert reused.value.code == 'PIPE_RECLAIMED', reused.value
        assert await quiet.rollback() == {'ok': True}
        for tx in later:
            assert (await tx.query(sql=f'SELECT name FROM {TABLE}'))['rows'] == [{'name': 'kept'}]
            await tx.rollback()
    finally:
        if token:
            await client.terminate(token)
        await client.disconnect()
