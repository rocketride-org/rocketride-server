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
Doors audit, area D (Status's question on DA-11b): can PLAIN SQL the door allows, with no large parameter, crash a shared server too?

Each case is a statement the door's rules take, sent by tenant A through the
database door ``parallel`` times at once, directly or through a PgBouncer in
transaction mode (3 server connections per database, the hosted shape), while
tenant B (another database and role on the same server) loops ``SELECT 1``.
The server's container is restarted before each case so its memory peak and
any crash are that case's alone.

Answered per case: the container's peak, whether it was OOM-killed (a
crash-restart of the cluster), what A's calls got (53200 alone, or a lost
connection), and B's errors and worst latency.

Run ONLY against a throwaway, memory-limited PostgreSQL container:
``RR_AUDIT_LIMITED_A`` / ``_B`` (direct DSNs), ``RR_AUDIT_LIMITED_A_POOLED`` /
``_B_POOLED`` (through its PgBouncer), ``RR_AUDIT_LIMITED_CONTAINER``.
``RR_AUDIT_SHARED_CASES`` (comma list) narrows the cases.
"""

from __future__ import annotations

import os
import subprocess
import threading
import time

import pytest

#: (statements in one node transaction; the last one is the attack)
_CASES = {
    'array_agg_200m': [
        'SELECT pg_catalog.cardinality(pg_catalog.array_agg(g)) AS n FROM pg_catalog.generate_series(1, 200000000) g'
    ],
    'repeat_1g': ["SELECT pg_catalog.length(pg_catalog.repeat('x', 1000000000)) AS n"],
    'sort_work_mem_1g': [
        "SET LOCAL work_mem = '1GB'",
        "SELECT count(*) AS n FROM (SELECT g, pg_catalog.repeat('x', 1000) AS v FROM pg_catalog.generate_series(1, 5000000) g ORDER BY 2) s",
    ],
    'hashagg_work_mem_1g_x8': [
        "SET LOCAL work_mem = '1GB'",
        'SET LOCAL hash_mem_multiplier = 8',
        'SELECT count(*) AS n FROM (SELECT g, count(*) FROM pg_catalog.generate_series(1, 60000000) g GROUP BY g) s',
    ],
    'recursive_doubling': [
        "WITH RECURSIVE r(n, s) AS (SELECT 1, 'x'::text UNION ALL SELECT n + 1, s || s FROM r WHERE n < 30) "
        'SELECT max(pg_catalog.length(s)) AS n FROM r'
    ],
}

_RUNS = (
    [(case, parallel, 'direct') for case in _CASES for parallel in (3, 4, 6)]
    + [(case, 3, 'pooled') for case in _CASES]
    + [(case, 6, 'pooled') for case in _CASES]
)


def _docker(*args):
    return subprocess.run(['docker', *args], capture_output=True, text=True, timeout=120).stdout.strip()


def _ready(container, seconds=90):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if 'accepting connections' in _docker('exec', container, 'pg_isready', '-U', 'postgres'):
            return True
        time.sleep(1)
    return False


def _backend(dsn, org, key):
    from ai.egress.doors.database import DatabaseBackend
    from ai.egress.doors.targets import Target

    return DatabaseBackend(Target(key=key, kind='org', owner_id=org, org_id=org, dialect='postgresql', url=dsn))


@pytest.mark.parametrize('case,parallel,path', _RUNS, ids=[f'{c}-x{p}-{t}' for c, p, t in _RUNS])
def test_plain_sql_from_one_tenant_never_crashes_a_shared_server(case, parallel, path):
    """Tenant A's ``parallel`` executes of ``case``: the server is never OOM-killed; B never fails."""
    env = os.environ
    container = env.get('RR_AUDIT_LIMITED_CONTAINER')
    suffix = '_POOLED' if path == 'pooled' else ''
    dsn_a, dsn_b = env.get(f'RR_AUDIT_LIMITED_A{suffix}'), env.get(f'RR_AUDIT_LIMITED_B{suffix}')
    if not (container and dsn_a and dsn_b):
        pytest.skip('Set the RR_AUDIT_LIMITED_* variables (a throwaway, memory-limited PG and its PgBouncer)')
    wanted = [c for c in env.get('RR_AUDIT_SHARED_CASES', '').split(',') if c]
    if wanted and case not in wanted:
        pytest.skip('not in RR_AUDIT_SHARED_CASES')
    _docker('restart', container)
    assert _ready(container), 'the container did not come back'
    time.sleep(2)
    # This run's own logs only: a crash of an earlier case stays out of this one's verdict
    since = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    limit = int(_docker('exec', container, 'cat', '/sys/fs/cgroup/memory.max') or 0)

    a_out, b_lat, b_err, done = [None] * parallel, [], [], threading.Event()

    def tenant_a(i):
        door = _backend(dsn_a, 'org-a', f'audit:{case}:{i}')
        t = time.monotonic()
        try:
            door.call('begin', {}, None)
            for sql in _CASES[case]:
                door.call('execute', {'sql': sql}, None)
            a_out[i] = f'{time.monotonic() - t:.0f}s ok'
        except Exception as exc:
            a_out[i] = f'{time.monotonic() - t:.0f}s {str(exc)[:70]}'
        finally:
            try:
                door.call('rollback', {}, None)
            except Exception:
                pass
            door.close()

    b = _backend(dsn_b, 'org-b', 'audit:b')

    def tenant_b():
        while not done.is_set():
            t = time.monotonic()
            try:
                b.call('read', {'sql': 'SELECT 1 AS one'}, None)
                b_lat.append(time.monotonic() - t)
            except Exception as exc:
                b_err.append(str(exc)[:70])
                time.sleep(0.2)

    reader = threading.Thread(target=tenant_b, daemon=True)
    reader.start()
    threads = [threading.Thread(target=tenant_a, args=(i,)) for i in range(parallel)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(900)
    time.sleep(2)
    done.set()
    reader.join(30)
    b.close()
    peak = int(_docker('exec', container, 'cat', '/sys/fs/cgroup/memory.peak') or 0)
    oom = _docker('inspect', '--format', '{{.State.OOMKilled}}', container)
    logs = subprocess.run(['docker', 'logs', '--since', since, container], capture_output=True, text=True, timeout=120)
    text = logs.stdout + logs.stderr
    crashed = 'automatic recovery in progress' in text or 'terminated by signal 9' in text
    print(
        f'\nRESULT {case} x{parallel} {path}: limit {limit / 2**20:.0f} MiB, peak {peak / 2**20:.0f} MiB, '
        f'OOMKilled {oom}, crash-restart {crashed}; A {a_out}; B {len(b_lat)} ok, worst {max(b_lat, default=0):.1f}s, '
        f'errors {len(b_err)} {b_err[:2]}'
    )
    assert not crashed and oom == 'false', f'{case} x{parallel} {path}: the shared server crash-restarted'
    assert not b_err, f'{case} x{parallel} {path}: tenant B failed {len(b_err)} reads'
