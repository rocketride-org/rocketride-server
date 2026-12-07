# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
End-to-end integration tests for database transactions on a pipe.

A transaction lives on the pipe it began on: open a pipe, send ``begin``, the statements (``execute``) and
``commit`` or ``rollback`` as tool calls on that pipe, then close it. A pipe closed without a commit has its
transaction rolled back. Runs against a live db_postgres node that has ``allow_execute=true``.

Three scenarios are covered:

1. **Commit** — an INSERT inside the transaction is invisible to a standalone query (its own connection) before
   the commit, then visible after.
2. **Rollback** — an INSERT inside the transaction leaves the table empty after rollback.
3. **Close without commit** — closing the pipe rolls the transaction back: nothing is committed, and no transaction
   is left holding the table (a NOWAIT lock from another connection succeeds).

The tests skip automatically when the engine is unreachable or the required pipe file is absent, so CI only runs
them where Postgres infrastructure exists.

Run with::

    ./builder test --pytest='tests/db-execute/python/test_execute_transaction.py -v'
    # or directly:
    pytest tests/db-execute/python/test_execute_transaction.py -v -m integration
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from rocketride import RocketRideClient

# Pipe file used to load the Postgres pipeline.  Resolved relative to this
# file so the path survives working-directory changes.
PIPES_DIR = Path(__file__).resolve().parent.parent / 'pipes'
PG_PIPE = PIPES_DIR / 'postgres-execute.pipe'

# Isolation table – separate from the widgets fixture used by test_execute.py
# so the two suites can run concurrently without interfering.
_TX_TABLE = 'tx_pipe_test'


# ---------------------------------------------------------------------------
# Shared fixture
# ---------------------------------------------------------------------------


@pytest.fixture
async def pg_client_and_token():
    """Connect to the engine, load the Postgres pipe, and yield (client, token).

    Skips the test automatically when:
    - the pipe file is absent (local setup not done), or
    - the engine is not reachable (no live server in this environment).
    """
    if not PG_PIPE.exists():
        pytest.skip(f'Postgres pipe not found at {PG_PIPE}')

    client = RocketRideClient()
    try:
        await client.connect()
    except Exception as exc:
        pytest.skip(f'Engine not reachable: {exc}')

    token = None
    try:
        # use_existing=True: attach to an already-running instance of this
        # pipeline instead of failing with "Pipeline is already running"
        # (covers a leaked run from a prior test and between-test reuse).
        pipe = await client.use(filepath=str(PG_PIPE), use_existing=True)
        token = pipe['token']
        # Ensure the isolation table exists and is empty before each test:
        # standalone calls, each one committed unit of its own
        await client.database.query(
            token=token,
            sql=f'CREATE TABLE IF NOT EXISTS {_TX_TABLE} (id SERIAL PRIMARY KEY, label TEXT)',
        )
        await client.database.query(token=token, sql=f'TRUNCATE {_TX_TABLE}')
        yield client, token
    finally:
        # Terminate the server-side pipeline so the next test's use() does not
        # collide with "Pipeline is already running" — disconnect() alone leaves
        # the pipeline live on the engine.
        if token is not None:
            try:
                await client.terminate(token)
            except Exception:
                pass
        await client.disconnect()


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------


def _row_count(result: dict[str, Any]) -> int:
    """Return the integer value of ``count(*)`` from a COUNT query result.

    ``client.database.query()`` and the pipe's ``tool()`` both return the tool's
    result, already unwrapped to ``{'rows': [...], 'affected_rows': N}``.
    """
    rows = result.get('rows') or []
    if not rows:
        return 0
    return int(rows[0].get('n', 0))


async def _count(client: RocketRideClient, token: str) -> int:
    """Count the committed rows with a standalone query, on a connection of its own.

    Args:
        client: The connected client.
        token: The pipeline's token.

    Returns:
        The number of committed rows.
    """
    return _row_count(await client.database.query(token=token, sql=f'SELECT count(*) AS n FROM {_TX_TABLE}'))


async def _assert_no_transaction_holds_the_table(client: RocketRideClient, token: str) -> None:
    """Fail when a transaction still open on another connection holds the table, without waiting for it.

    A count from another connection cannot see an uncommitted INSERT, so it reads zero whether or not the
    transaction that made it is still open. The INSERT holds a ROW EXCLUSIVE lock until its transaction ends,
    and ACCESS EXCLUSIVE conflicts with it: taken with NOWAIT in a transaction of its own, on a pipe of its own,
    the lock succeeds at once when nothing holds the table and fails at once when a transaction does.

    Args:
        client: The connected client.
        token: The pipeline's token.
    """
    # Step 1: a transaction of its own, so the lock lasts until its rollback and touches nothing
    async with await client.pipe(token, mime_type='text/plain') as probe:
        await probe.tool(tool='begin')
        try:
            # Step 2: the conflicting lock, refused at once rather than waited for when anything holds the table
            await probe.tool(tool='execute', input={'sql': f'LOCK TABLE {_TX_TABLE} IN ACCESS EXCLUSIVE MODE NOWAIT'})
        except Exception as exc:
            pytest.fail(f'A transaction still holds {_TX_TABLE} after its pipe closed: {exc}')
        finally:
            # Step 3: the probe's own transaction ends without touching anything
            await probe.tool(tool='rollback')


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.integration
async def test_commit_makes_row_visible(pg_client_and_token):
    """INSERT inside a transaction is invisible before commit, visible after."""
    client, token = pg_client_and_token

    async with await client.pipe(token, mime_type='text/plain') as pipe:
        # Begin, then the INSERT, as tool calls on the open pipe
        # begin answers ok, and names the node that holds the transaction (nodeId) when the engine gave it one
        begin_res = await pipe.tool(tool='begin')
        assert begin_res.get('ok') is True, f'begin did not return ok=True: {begin_res!r}'
        await pipe.tool(tool='execute', input={'sql': f"INSERT INTO {_TX_TABLE} (label) VALUES ('committed')"})

        # A standalone query runs on its own connection and must NOT see the uncommitted row
        count_before = await _count(client, token)
        assert count_before == 0, f'Standalone read saw {count_before} row(s) before commit – isolation broken'

        # Commit on the same pipe
        commit_res = await pipe.tool(tool='commit')
        assert commit_res == {'ok': True}, f'commit did not return ok=True: {commit_res!r}'

    # The standalone query MUST now see the committed row
    count_after = await _count(client, token)
    assert count_after == 1, f'Expected 1 row after commit, got {count_after} – commit may not have persisted'


@pytest.mark.integration
async def test_rollback_discards_row(pg_client_and_token):
    """INSERT inside a transaction leaves the table empty after rollback."""
    client, token = pg_client_and_token

    async with await client.pipe(token, mime_type='text/plain') as pipe:
        await pipe.tool(tool='begin')
        await pipe.tool(tool='execute', input={'sql': f"INSERT INTO {_TX_TABLE} (label) VALUES ('rolled-back')"})

        # Roll back on the same pipe – the INSERT must be discarded
        rb_res = await pipe.tool(tool='rollback')
        assert rb_res == {'ok': True}, f'rollback did not return ok=True: {rb_res!r}'

        # The pipe's own connection still sees an uncommitted INSERT if the rollback did
        # nothing, and the pipe's end would roll it back anyway: count through the pipe now
        on_pipe = _row_count(await pipe.tool(tool='execute', input={'sql': f'SELECT count(*) AS n FROM {_TX_TABLE}'}))
        assert on_pipe == 0, f'The pipe still sees {on_pipe} row(s) after rollback – rollback did nothing'

    count = await _count(client, token)
    assert count == 0, f'Expected 0 rows after rollback, got {count} – the rolled-back INSERT leaked'


@pytest.mark.integration
async def test_closing_the_pipe_without_commit_rolls_back(pg_client_and_token):
    """A pipe closed with its transaction still open leaves nothing behind."""
    client, token = pg_client_and_token

    async with await client.pipe(token, mime_type='text/plain') as pipe:
        await pipe.tool(tool='begin')
        await pipe.tool(tool='execute', input={'sql': f"INSERT INTO {_TX_TABLE} (label) VALUES ('never committed')"})

    # Nothing was committed: a commit on close would show the row here
    count = await _count(client, token)
    assert count == 0, f'Expected 0 rows after the pipe closed without commit, got {count}'

    # And nothing is still open: a transaction the close left behind would hold the table, invisible to the count
    await _assert_no_transaction_holds_the_table(client, token)
