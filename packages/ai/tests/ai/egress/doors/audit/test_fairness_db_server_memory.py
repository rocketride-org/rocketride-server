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
Doors audit, area D (DA-11 residual): one tenant's frame-sized parameters against the DATABASE SERVER other tenants share.

A bound value has no cap below the frame (65 MiB). PostgreSQL parses the
statement text the door sends with the value in place, and for a 30-million
element array it tries a 1 GiB allocation. On the hosted edition one cluster
serves many tenants. Tenant A sends ``RR_AUDIT_PARALLEL`` (default 4) such
calls at once; tenant B, another database and role on the SAME server, reads
``SELECT 1`` meanwhile. Measured: the server's memory peak (its container's
cgroup ``memory.peak``), an OOM kill, and every error and the worst latency B
sees.

Run ONLY against a throwaway PostgreSQL whose container has a memory limit
(never a shared or someone's server): ``RR_AUDIT_LIMITED_A`` / ``_B`` (the two
tenants' DSNs) and ``RR_AUDIT_LIMITED_CONTAINER`` (its docker name). Skipped
without them.
"""

from __future__ import annotations

import os
import subprocess
import threading
import time

import pytest


def _docker(container, *cmd):
    return subprocess.run(
        ['docker', *cmd[:1], container, *cmd[1:]], capture_output=True, text=True, timeout=60
    ).stdout.strip()


def _backend(dsn, org, key):
    from ai.egress.doors.database import DatabaseBackend
    from ai.egress.doors.targets import Target

    return DatabaseBackend(Target(key=key, kind='org', owner_id=org, org_id=org, dialect='postgresql', url=dsn))


def test_one_tenants_parallel_frame_sized_calls_never_hurt_another_tenant_on_the_same_server():
    """A's parallel calls: the server is never OOM-killed and B's reads never fail or wait more than 2 s."""
    dsn_a, dsn_b = os.environ.get('RR_AUDIT_LIMITED_A'), os.environ.get('RR_AUDIT_LIMITED_B')
    container = os.environ.get('RR_AUDIT_LIMITED_CONTAINER')
    if not (dsn_a and dsn_b and container):
        pytest.skip(
            'Set RR_AUDIT_LIMITED_A, RR_AUDIT_LIMITED_B and RR_AUDIT_LIMITED_CONTAINER (a throwaway, memory-limited PG)'
        )
    parallel = int(os.environ.get('RR_AUDIT_PARALLEL', '4'))
    limit = int(_docker(container, 'exec', 'cat', '/sys/fs/cgroup/memory.max') or 0)
    # memory.peak only rises: write to it resets it on recent kernels; read the starting value either way
    _docker(container, 'exec', 'sh', '-c', 'echo 0 > /sys/fs/cgroup/memory.peak 2>/dev/null || true')
    start_peak = int(_docker(container, 'exec', 'cat', '/sys/fs/cgroup/memory.peak') or 0)
    starts_before = _docker(container, 'inspect', '--format', '{{.RestartCount}} {{.State.StartedAt}}')

    values = [0] * 30_000_000
    a_out, b_lat, b_err, done = [None] * parallel, [], [], threading.Event()
    b = _backend(dsn_b, 'org-b', 'audit:b')
    b.call('read', {'sql': 'SELECT 1 AS one'}, None)

    def tenant_a(i):
        door = _backend(dsn_a, 'org-a', f'audit:a{i}')
        t = time.monotonic()
        try:
            door.call('execute', {'sql': 'SELECT cardinality($1::int[]) AS n', 'params': [values]}, None)
            a_out[i] = f'answered in {time.monotonic() - t:.0f}s'
        except Exception as exc:
            a_out[i] = f'{time.monotonic() - t:.0f}s {type(exc).__name__}: {str(exc)[:90]}'
        finally:
            door.close()

    def tenant_b():
        while not done.is_set():
            t = time.monotonic()
            try:
                b.call('read', {'sql': 'SELECT 1 AS one'}, None)
                b_lat.append(time.monotonic() - t)
            except Exception as exc:
                b_err.append(f'{type(exc).__name__}: {str(exc)[:90]}')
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
    peak = int(_docker(container, 'exec', 'cat', '/sys/fs/cgroup/memory.peak') or 0)
    oom = _docker(container, 'inspect', '--format', '{{.State.OOMKilled}}')
    starts_after = _docker(container, 'inspect', '--format', '{{.RestartCount}} {{.State.StartedAt}}')
    killed = _docker(container, 'logs', '--since', '20m').count('was terminated by signal 9')
    print(
        f'\nlimit {limit / 2**20:.0f} MiB; peak {start_peak / 2**20:.0f} -> {peak / 2**20:.0f} MiB; OOMKilled {oom}; '
        f'backends killed by signal 9: {killed}; restarts {starts_before} -> {starts_after}\n'
        f'A x{parallel}: {a_out}\nB: {len(b_lat)} reads ok, worst {max(b_lat, default=0):.2f}s, errors {len(b_err)}: {b_err[:3]}'
    )
    assert killed == 0 and oom == 'false', 'the shared server lost backends to the OOM killer'
    assert not b_err, f'tenant B failed {len(b_err)} reads: {b_err[:3]}'
    assert max(b_lat, default=0) < 2.0, f'tenant B waited {max(b_lat):.1f}s'
