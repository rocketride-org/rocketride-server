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
A cancel (the watchdog's, a close's) landing at each step of an operation, and the state it leaves.

``DatabaseBackend.cancel`` is called from another thread while an operation
runs. For each step it can land in, what the node is told must match the
database afterwards, the handle must work on its next call, and no backend of
the tenant may be left idle in a transaction:

- a read running (pg_sleep);
- an execute inside the node's transaction, after a row was written: the
  transaction is gone, so commit must not report it committed, and the row
  must not be there;
- a cursor's FETCH whose rows take long to compute;
- a COMMIT whose deferred trigger takes long.

Live: ``RR_TEST_PG_DSN`` (tenant) and ``RR_AUDIT_PG_ADMIN_DSN``.
"""

from __future__ import annotations

import os
import threading
import time
from uuid import uuid4

import pytest

psycopg2 = pytest.importorskip('psycopg2')


def _env():
    dsn, admin = os.environ.get('RR_TEST_PG_DSN'), os.environ.get('RR_AUDIT_PG_ADMIN_DSN')
    if not dsn or not admin:
        pytest.skip('Set RR_TEST_PG_DSN and RR_AUDIT_PG_ADMIN_DSN')
    return dsn, admin


def _door(dsn, key):
    from ai.egress.doors.database import DatabaseBackend
    from ai.egress.doors.targets import Target

    return DatabaseBackend(Target(key=key, kind='org', owner_id='o', org_id='o', dialect='postgresql', url=dsn))


def _admin(admin, sql, params=()):
    conn = psycopg2.connect(admin)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall() if cur.description else None
    finally:
        conn.close()


def _step(door, op, args=None):
    try:
        body, _ = door.call(op, args or {}, None)
        return f'ok {str(body)[:60]}'
    except Exception as exc:
        return f'{type(exc).__name__}[{getattr(exc, "kind", "")}]: {str(exc)[:120]}'


def _cancel_during(door, op, args, wait=1.0):
    """Run ``op`` in a thread, cancel it after ``wait`` s, return what the op was told and how long the cancel took."""
    told = {}

    def run():
        told['op'] = _step(door, op, args)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    time.sleep(wait)
    t = time.monotonic()
    door.cancel()
    thread.join(30)
    return told.get('op', 'still running'), time.monotonic() - t


def _idle_in_transaction(admin, dsn):
    from sqlalchemy.engine import make_url

    time.sleep(1)
    rows = _admin(
        admin,
        "SELECT count(*) FROM pg_catalog.pg_stat_activity WHERE state LIKE 'idle in transaction%%' AND usename = %s",
        (make_url(dsn).username,),
    )
    return rows[0][0]


def test_a_cancel_during_a_read_leaves_the_handle_working():
    dsn, admin = _env()
    door = _door(dsn, 'audit:cancel-read')
    try:
        told, took = _cancel_during(door, 'read', {'sql': 'SELECT pg_catalog.pg_sleep(60) AS s', 'timeout': 120})
        after = _step(door, 'read', {'sql': 'SELECT 1 AS one'})
    finally:
        door.close()
    print(f'\nread: told {told!r} ({took:.1f}s); next {after}')
    assert '[timeout]' in told and took < 10
    assert after.startswith('ok')
    assert _idle_in_transaction(admin, dsn) == 0


def test_a_cancel_during_an_execute_in_the_nodes_transaction_never_reports_it_committed():
    dsn, admin = _env()
    table = f'rr_audit_{uuid4().hex[:8]}'
    door = _door(dsn, 'audit:cancel-tx')
    door.call('execute', {'sql': f'CREATE TABLE {table} (v int)'}, None)
    try:
        door.call('begin', {}, None)
        door.call('execute', {'sql': f'INSERT INTO {table} VALUES (1)'}, None)
        told, took = _cancel_during(door, 'execute', {'sql': 'SELECT pg_catalog.pg_sleep(60) AS s'})
        committed = _step(door, 'commit')
        rows = _admin(admin, f'SELECT count(*) FROM public.{table}')[0][0]
        after = _step(door, 'read', {'sql': 'SELECT 1 AS one'})
    finally:
        _step(door, 'rollback')
        _step(door, 'execute', {'sql': f'DROP TABLE IF EXISTS {table}'})
        door.close()
    print(f'\nexecute in tx: told {told!r} ({took:.1f}s); commit told {committed!r}; rows {rows}; next {after}')
    assert not committed.startswith('ok') or rows == 1, f'commit said done but the row is not there: {committed}'
    if rows == 0:
        assert not committed.startswith('ok'), f'the transaction was lost but commit answered ok: {committed}'
    assert after.startswith('ok')
    assert _idle_in_transaction(admin, dsn) == 0


def test_a_cancel_during_a_cursor_fetch_leaves_the_handle_working():
    dsn, admin = _env()
    door = _door(dsn, 'audit:cancel-cursor')
    try:
        opened, _ = door.call(
            'cursor_open',
            {'sql': 'SELECT g, pg_catalog.pg_sleep(0.5) AS s FROM pg_catalog.generate_series(1, 200) g'},
            None,
        )
        told, took = _cancel_during(door, 'cursor_fetch', {'cursorId': opened['cursorId'], 'maxRows': 200})
        again = _step(door, 'cursor_fetch', {'cursorId': opened['cursorId'], 'maxRows': 1})
        after = _step(door, 'read', {'sql': 'SELECT 1 AS one'})
    finally:
        door.close()
    print(f'\ncursor: told {told!r} ({took:.1f}s); same cursor after {again!r}; next read {after}')
    assert '[timeout]' in told and took < 10
    assert after.startswith('ok')
    assert _idle_in_transaction(admin, dsn) == 0


# Counts the process's byte pool or the database's backends: one worker at a time under --dist loadgroup
@pytest.mark.xdist_group('doors-live-shared')
def test_a_cancel_during_a_commit_says_whether_it_is_known_to_have_applied():
    """A deferred trigger makes COMMIT slow; a cancel during it: the words and the row agree (or say 'not known')."""
    dsn, admin = _env()
    table = f'rr_audit_{uuid4().hex[:8]}'
    door = _door(dsn, 'audit:cancel-commit')
    door.call('execute', {'sql': f'CREATE TABLE {table} (v int)'}, None)
    # The trigger's function is made on a direct connection as the same role: the door makes no function on a
    # PostgreSQL target
    _admin(
        dsn,
        f'CREATE FUNCTION {table}_slow() RETURNS trigger LANGUAGE plpgsql AS '
        '$$BEGIN PERFORM pg_catalog.pg_sleep(30); RETURN NULL; END$$',
    )
    door.call(
        'execute',
        {
            'sql': f'CREATE CONSTRAINT TRIGGER {table}_t AFTER INSERT ON {table} DEFERRABLE INITIALLY DEFERRED '
            f'FOR EACH ROW EXECUTE FUNCTION {table}_slow()'
        },
        None,
    )
    try:
        door.call('begin', {}, None)
        door.call('execute', {'sql': f'INSERT INTO {table} VALUES (1)'}, None)
        told, took = _cancel_during(door, 'commit', {})
        rows = _admin(admin, f'SELECT count(*) FROM public.{table}')[0][0]
        after = _step(door, 'read', {'sql': 'SELECT 1 AS one'})
    finally:
        _step(door, 'rollback')
        _step(door, 'execute', {'sql': f'DROP TABLE IF EXISTS {table}'})
        _step(door, 'execute', {'sql': f'DROP FUNCTION IF EXISTS {table}_slow()'})
        door.close()
    print(f'\ncommit: told {told!r} ({took:.1f}s); rows {rows}; next {after}')
    if told.startswith('ok'):
        assert rows == 1, 'commit answered ok but the row is not there'
    else:
        assert rows == 0 or 'not known' in told, f'commit was told failed but the row is there: {told}'
    assert after.startswith('ok')
    assert _idle_in_transaction(admin, dsn) == 0
