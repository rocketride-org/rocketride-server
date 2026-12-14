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
The process's memory stays bounded for every row shape and side channel a node can make PostgreSQL send.

The server process holds no more than the stated bounds, whatever row
shape, type, statement or sequence of calls a node uses. One
operation's reply is at most ``MAX_RESULT_BYTES`` (64 MiB); the wire gate
never forwards past its armed budget. Each case below goes through the
database door on a real PostgreSQL and measures the process's PEAK working set
(Windows) or peak RSS, so run each case in its own process
(``-k "<case>"``): the bound is the reply cap times the shaping factor the
design states (about 3x, plus 16 bytes per column) plus the interpreter's
churn: 320 MiB.

Live: ``RR_TEST_PG_DSN``; skipped without it.
"""

from __future__ import annotations

import os
import time
from typing import Optional
from uuid import uuid4

import pytest

#: The bound on one operation's growth of the process peak.
_BOUND = 320 * 1024 * 1024

_COLS = ', '.join(f"pg_catalog.repeat('c', 100) AS c{i}" for i in range(1600))

#: (case, op, args): each a node's call that makes PostgreSQL send far more than one reply may carry.
_CASES = {
    '1600_columns_many_rows': (
        'read',
        {'sql': f'SELECT {_COLS} FROM pg_catalog.generate_series(1, 2000) g', 'maxRows': 25000},
    ),
    'millions_of_tiny_rows_read': (
        'read',
        {'sql': 'SELECT g FROM pg_catalog.generate_series(1, 5000000) g', 'maxRows': 25000},
    ),
    'millions_of_tiny_rows_execute': (
        'execute',
        {'sql': 'SELECT g FROM pg_catalog.generate_series(1, 5000000) g', 'maxRows': 25000},
    ),
    'one_near_gib_value': ('read', {'sql': "SELECT pg_catalog.repeat('v', 1000000000) AS v"}),
    'ten_100mib_values': (
        'read',
        {'sql': "SELECT pg_catalog.repeat('v', 100000000) AS v FROM pg_catalog.generate_series(1, 10)"},
    ),
    'huge_jsonb': (
        'read',
        {
            'sql': 'SELECT pg_catalog.jsonb_agg(g) AS j FROM pg_catalog.generate_series(1, 30000000) g',
        },
    ),
    'huge_json_text': (
        'read',
        {'sql': "SELECT ('[' || pg_catalog.repeat('1,', 100000000) || '1]')::json AS j"},
    ),
    # Called through the door, made on a direct connection (_BODIES): the door makes no function on PostgreSQL
    'notice_flood': ('execute', {'sql': 'SELECT {fn}()'}),
    'huge_error_message': ('execute', {'sql': 'SELECT {fn}()'}),
    'notify_flood': (
        'execute',
        {
            'sql': "SELECT pg_catalog.count(pg_catalog.pg_notify('rr_audit', pg_catalog.repeat('p', 7900))) "
            'FROM pg_catalog.generate_series(1, 60000)'
        },
    ),
    'returning_huge': (
        'execute',
        {
            'sql': "WITH x AS (SELECT pg_catalog.repeat('r', 1000000) AS v FROM pg_catalog.generate_series(1, 400)) SELECT v FROM x"
        },
    ),
    'cursor_huge_rows': (
        'cursor',
        {'sql': "SELECT pg_catalog.repeat('k', 50000000) AS v FROM pg_catalog.generate_series(1, 20)"},
    ),
}


#: The plpgsql bodies of the cases that call a function, made as the same role on a direct connection.
_BODIES = {
    'notice_flood': "BEGIN FOR i IN 1..300000 LOOP RAISE NOTICE '%', pg_catalog.repeat('n', 8000); END LOOP; END",
    'huge_error_message': "BEGIN RAISE EXCEPTION '%', pg_catalog.repeat('e', 200000000); END",
}


def _function(dsn: str, body: Optional[str], drop: str = '') -> str:
    """Make a void plpgsql function of ``body`` on a direct connection and return its name; with ``drop``, drop it."""
    import psycopg2

    conn = psycopg2.connect(dsn)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            if drop:
                cur.execute(f'DROP FUNCTION IF EXISTS {drop}()')
                return drop
            name = f'public.rr_audit_{uuid4().hex[:8]}'
            cur.execute(f'CREATE FUNCTION {name}() RETURNS void LANGUAGE plpgsql AS $body$ {body} $body$')
            return name
    finally:
        conn.close()


def _peak() -> int:
    psutil = pytest.importorskip('psutil')
    info = psutil.Process().memory_info()
    peak = getattr(info, 'peak_wset', None)
    if peak is not None:
        return peak
    import resource

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024


@pytest.mark.parametrize('case', sorted(_CASES))
def test_no_row_shape_or_side_channel_grows_the_process_past_one_replys_bound(case):
    """One node call of each shape: the process peak grows by less than one reply's bound, whatever the door answers."""
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN')
    from ai.egress.doors.database import DatabaseBackend
    from ai.egress.doors.targets import Target

    op, args = _CASES[case]
    made = _function(dsn, _BODIES[case]) if case in _BODIES else ''
    if made:
        args = {'sql': args['sql'].format(fn=made)}
    door = DatabaseBackend(
        Target(key=f'audit:{case}', kind='org', owner_id='o', org_id='o', dialect='postgresql', url=dsn)
    )
    if case == 'notify_flood':
        door.call('execute', {'sql': 'LISTEN rr_audit'}, None)
    before = _peak()
    start = time.monotonic()
    try:
        if op == 'cursor':
            opened, _ = door.call('cursor_open', args, None)
            told = []
            for _ in range(25):
                page, _ = door.call('cursor_fetch', {'cursorId': opened['cursorId'], 'maxRows': 1}, None)
                told.append(len(page.get('rows') or []))
                if not page.get('rows'):
                    break
            outcome = f'pages {told}'
        else:
            body, _ = door.call(op, args, None)
            outcome = f'answered: {len(body.get("rows") or [])} rows, keys {sorted(body)}'
    except Exception as exc:  # a refusal is a fine answer; the memory is what is under test
        outcome = f'{type(exc).__name__}: {str(exc)[:160]}'
    took = time.monotonic() - start
    grew = _peak() - before
    try:
        follow = door.call('read', {'sql': 'SELECT 1 AS one'}, None)[0].get('rows')
    except Exception as exc:
        follow = f'{type(exc).__name__}: {str(exc)[:80]}'
    door.close()
    if made:
        _function(dsn, None, drop=made)
    print(f'\n[{case}] {took:.1f}s -> {outcome}; peak grew {grew / 2**20:.0f} MiB; next read {follow}')
    assert grew < _BOUND, f'[{case}] the process peak grew {grew / 2**20:.0f} MiB (bound {_BOUND / 2**20:.0f})'


def test_concurrent_cursor_pages_of_many_orgs_stay_within_the_pool():
    """
    Twelve bindings of twelve orgs fetch 50 MB rows through cursors at once, the pool at its floor.

    The pool (``RR_DOORS_MEMORY_BYTES``, set to its floor of 1,536 MiB for
    this run: set it in the environment BEFORE the process starts) is the
    process bound the design states. Every cursor_fetch page is charged to
    the pool, so twelve operations at once stay within it. Run alone:
    ``RR_DOORS_MEMORY_BYTES=1 ... -k concurrent_cursor``.
    """
    _concurrent_cursor_pages("SELECT pg_catalog.repeat('k', 50000000) AS v FROM pg_catalog.generate_series(1, 4)")


def test_concurrent_bytea_cursor_pages_of_many_orgs_stay_within_the_pool():
    """
    The same for a bytea row: 25 MB of bytes, 50 MB of hex text on the wire, written to JSON as base64.

    A 50 MB bytea is 100 MB of hex, past the 64 MiB reply cap, and the
    guard refuses it on the server; 25 MB is the largest of this shape a
    page carries. Run alone: ``RR_DOORS_MEMORY_BYTES=1 ... -k concurrent_bytea``.
    """
    _concurrent_cursor_pages(
        "SELECT pg_catalog.decode(pg_catalog.repeat('k', 25000000), 'escape') AS v "
        'FROM pg_catalog.generate_series(1, 4)'
    )


def test_concurrent_json_cursor_pages_of_many_orgs_stay_within_the_pool():
    """
    The same for a wide json row: one 50 MB json value, its string member shaped by the door's json writer.

    Run alone: ``RR_DOORS_MEMORY_BYTES=1 ... -k concurrent_json``.
    """
    _concurrent_cursor_pages(
        "SELECT pg_catalog.json_build_object('a', pg_catalog.repeat('k', 50000000)) AS v "
        'FROM pg_catalog.generate_series(1, 4)'
    )


def _concurrent_cursor_pages(sql):
    """Twelve orgs' cursors over ``sql`` at once, four pages of one row each; the peak within the pool + 256 MiB."""
    import threading

    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN')
    from ai.egress.doors.charge import release_reply
    from ai.egress.doors.database import DatabaseBackend
    from ai.egress.doors.memory import memory_bytes
    from ai.egress.doors.backend import forget_frames
    from ai.egress.doors.targets import Target

    pool = memory_bytes()
    doors = [
        DatabaseBackend(
            Target(
                key=f'audit:org{i}', kind='org', owner_id=f'org-{i}', org_id=f'org-{i}', dialect='postgresql', url=dsn
            )
        )
        for i in range(12)
    ]
    outcomes, start = [None] * 12, threading.Barrier(12)

    def run(i):
        door = doors[i]
        start.wait()
        try:
            # Called past the listener, so this gives back what the listener would: each reply's charge once read,
            # a failure's frames once answered
            opened, _ = door.call('cursor_open', {'sql': sql}, None)
            release_reply(opened)
            got = 0
            for _ in range(4):
                page, _ = door.call('cursor_fetch', {'cursorId': opened['cursorId'], 'maxRows': 1}, None)
                got += len(page.get('rows') or [])
                release_reply(page)
                page = None
            outcomes[i] = f'{got} rows'
        except Exception as exc:
            forget_frames(exc)
            outcomes[i] = f'{type(exc).__name__}: {str(exc)[:80]}'

    before = _peak()
    threads = [threading.Thread(target=run, args=(i,)) for i in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(600)
    grew = _peak() - before
    for door in doors:
        door.close()
    print(f'\npool {pool / 2**20:.0f} MiB; peak grew {grew / 2**20:.0f} MiB; outcomes {outcomes}')
    assert grew < pool + 256 * 1024 * 1024, (
        f'twelve operations grew the process {grew / 2**20:.0f} MiB past a {pool / 2**20:.0f} MiB pool'
    )
