# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
Doors audit, area E: what the node is told when the connection under it ends, and that the transaction cap never leaks.

Claim 6: a transaction said to be rolled back is rolled back, and what the
node is told matches the database. Claim 4: the open-transaction cap per
binding (``RR_DOORS_MAX_TRANSACTIONS``) cannot be leaked or exhausted.

Live: ``RR_TEST_PG_DSN`` (tenant) and ``RR_AUDIT_PG_ADMIN_DSN`` (a role that may
terminate the tenant's backends and read pg_stat_activity). Skipped without them.
"""

from __future__ import annotations

import os
import time
from uuid import uuid4

import pytest

psycopg2 = pytest.importorskip('psycopg2')


def _dsns():
    dsn, admin = os.environ.get('RR_TEST_PG_DSN'), os.environ.get('RR_AUDIT_PG_ADMIN_DSN')
    if not dsn or not admin:
        pytest.skip('Set RR_TEST_PG_DSN and RR_AUDIT_PG_ADMIN_DSN')
    return dsn, admin


def _backend(dsn, key, holder=''):
    from ai.egress.doors.database import DatabaseBackend
    from ai.egress.doors.targets import Target

    return DatabaseBackend(
        Target(key=key, kind='org', owner_id='o', org_id='o', dialect='postgresql', url=dsn, holder=holder)
    )


def _step(door, op, args=None):
    try:
        body, _ = door.call(op, args or {}, None)
        return f'ok {str(body)[:80]}'
    except Exception as exc:
        return f'{type(exc).__name__}[{getattr(exc, "kind", "")}]: {str(exc)[:140]}'


def _admin(admin, sql, params=()):
    conn = psycopg2.connect(admin)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall() if cur.description else None
    finally:
        conn.close()


def test_a_backend_the_server_kills_mid_transaction_is_told_as_rolled_back_and_is():
    """The node's transaction holds a row; the server terminates its backend; commit says so, and the row is not there."""
    dsn, admin = _dsns()
    table = f'rr_audit_{uuid4().hex[:8]}'
    door = _backend(dsn, 'audit:killed')
    door.call('execute', {'sql': f'CREATE TABLE {table} (v int)'}, None)
    told = {}
    try:
        door.call('begin', {}, None)
        door.call('execute', {'sql': f'INSERT INTO {table} VALUES (1)'}, None)
        marker = f'rr_audit_kill_{uuid4().hex[:6]}'
        door.call('execute', {'sql': f"SELECT pg_catalog.set_config('application_name', '{marker}', false)"}, None)
        killed = _admin(
            admin,
            'SELECT pg_catalog.pg_terminate_backend(pid) FROM pg_catalog.pg_stat_activity WHERE application_name = %s',
            (marker,),
        )
        assert killed and killed[0][0], 'the backend was not found to kill'
        time.sleep(0.5)
        told['execute'] = _step(door, 'execute', {'sql': f'INSERT INTO {table} VALUES (2)'})
        told['commit'] = _step(door, 'commit')
        told['read'] = _step(door, 'read', {'sql': f'SELECT count(*) AS n FROM {table}'})
        rows = _admin(admin, f'SELECT count(*) FROM {table}')[0][0]
    finally:
        _step(door, 'rollback')
        _step(door, 'execute', {'sql': f'DROP TABLE IF EXISTS {table}'})
        door.close()
    print(f'\n{told}; rows in the table: {rows}')
    assert rows == 0, f'the killed transaction left {rows} row(s)'
    assert not told['commit'].startswith('ok'), f'commit after the kill was answered ok: {told["commit"]}'
    assert '[lost]' in told['commit'] or 'rolled back' in told['commit'], f'commit words: {told["commit"]}'
    assert told['read'].startswith('ok'), f'the handle did not recover: {told["read"]}'


# Counts the process's byte pool or the database's backends: one worker at a time under --dist loadgroup
@pytest.mark.xdist_group('doors-live-shared')
def test_the_transaction_cap_comes_back_after_handles_are_dropped_without_rollback():
    """One binding opens its cap of transactions on several handles, drops them all; it can open the cap again."""
    dsn, admin = _dsns()
    from ai.egress.doors.database import MAX_OPEN_TRANSACTIONS

    holder = f'binding-{uuid4().hex[:6]}'
    for round_ in range(3):
        doors = [_backend(dsn, f'audit:cap{round_}-{i}', holder=holder) for i in range(MAX_OPEN_TRANSACTIONS + 1)]
        told = [_step(door, 'begin') for door in doors]
        opened = sum(1 for t in told if t.startswith('ok'))
        for door in doors:
            door.close()  # no rollback, no commit: the handle just goes
        print(
            f'\nround {round_}: {opened} of {len(doors)} begins opened (cap {MAX_OPEN_TRANSACTIONS}); last: {told[-1]}'
        )
        assert opened == MAX_OPEN_TRANSACTIONS, (
            f'round {round_}: {opened} transactions opened, cap {MAX_OPEN_TRANSACTIONS}'
        )
    from sqlalchemy.engine import make_url

    time.sleep(1)
    left = _admin(
        admin,
        "SELECT count(*) FROM pg_catalog.pg_stat_activity WHERE state LIKE 'idle in transaction%%' AND usename = %s",
        (make_url(dsn).username,),
    )
    assert left[0][0] == 0, f'{left[0][0]} backend(s) of the tenant left idle in a transaction after the handles closed'


def test_a_with_hold_cursor_never_outlives_its_handle_on_the_pooled_connection():
    """Behind PgBouncer: a node's DECLARE ... WITH HOLD, its handle closed; no later door call finds that cursor."""
    dsn = os.environ.get('RR_AUDIT_PG_DSN_POOLED')
    if not dsn:
        pytest.skip('Set RR_AUDIT_PG_DSN_POOLED')
    name = f'rr_audit_c_{uuid4().hex[:6]}'
    door = _backend(dsn, 'audit:hold')
    told = _step(
        door,
        'execute',
        {'sql': f'DECLARE {name} CURSOR WITH HOLD FOR SELECT g FROM pg_catalog.generate_series(1, 5) g'},
    )
    door.close()
    found = []
    for i in range(9):
        other = _backend(dsn, f'audit:other{i}')
        found.append(
            _step(other, 'read', {'sql': f"SELECT count(*) AS n FROM pg_catalog.pg_cursors WHERE name = '{name}'"})
        )
        other.close()
    print(f'\ndeclare: {told}; later reads: {found}')
    assert all('"n":0' in f or "'n': 0" in f or 'n":0' in f for f in found), (
        f'a later door call found the held cursor: {found}'
    )


def test_another_node_cannot_fetch_a_held_cursor_it_never_declared():
    """Behind PgBouncer: node A holds a cursor over its rows; node B, another handle of the tenant, FETCHes it: refused or empty."""
    dsn = os.environ.get('RR_AUDIT_PG_DSN_POOLED')
    if not dsn:
        pytest.skip('Set RR_AUDIT_PG_DSN_POOLED')
    name = f'rr_audit_c_{uuid4().hex[:6]}'
    a = _backend(dsn, 'audit:holder-a')
    a.call(
        'execute',
        {
            'sql': f"DECLARE {name} CURSOR WITH HOLD FOR SELECT 'node-a-private-' || g AS v FROM pg_catalog.generate_series(1, 5) g"
        },
        None,
    )
    a.close()
    seen = []
    for i in range(6):
        b = _backend(dsn, f'audit:reader-b{i}')
        seen.append(_step(b, 'execute', {'sql': f'FETCH 5 FROM {name}'}))
        b.close()
    print(f"\nnode B FETCH of A's held cursor: {seen}")
    assert not any('node-a-private' in s for s in seen), f"node B read node A's held cursor: {seen}"


def test_a_temp_table_never_reaches_another_nodes_door_call():
    """Behind PgBouncer: node A creates a TEMP table with a row; node B's later door calls never see it."""
    dsn = os.environ.get('RR_AUDIT_PG_DSN_POOLED')
    if not dsn:
        pytest.skip('Set RR_AUDIT_PG_DSN_POOLED')
    name = f'rr_audit_t_{uuid4().hex[:6]}'
    a = _backend(dsn, 'audit:temp-a')
    created = _step(a, 'execute', {'sql': f"CREATE TEMP TABLE {name} AS SELECT 'node-a-temp' AS v"})
    a.close()
    seen = []
    for i in range(6):
        b = _backend(dsn, f'audit:temp-b{i}')
        seen.append(_step(b, 'read', {'sql': f'SELECT v FROM {name}'}))
        b.close()
    print(f'\ncreate: {created}; node B reads: {seen}')
    assert not any('node-a-temp' in s for s in seen), f"node B read node A's temp table: {seen}"
