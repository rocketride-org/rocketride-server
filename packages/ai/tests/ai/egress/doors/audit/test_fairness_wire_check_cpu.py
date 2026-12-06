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
Doors audit, area D: one tenant's single call against another org's door calls.

``one_wire_statement`` scans the text exactly as psycopg2 will send it, with
the values in place, and that text has no size limit (statements.py: "The
text is not held to MAX_STATEMENT_CHARS"). The only bound on a call's values
is the frame (``MAX_FRAME``, 65 MiB). One ``int[]`` parameter of tens of
millions of zeros fits in a frame and becomes an ``ARRAY[0,0,...]`` of tens of
millions of tokens, scanned in pure Python (holding the GIL) on a doors worker.

Tenant A (org A) sends that one execute; tenant B (org B, another database)
reads ``SELECT 1`` in a loop meanwhile. The claim under attack is fairness:
one tenant cannot make another's door calls wait. Measured: B's worst
latency while A's call runs, and A's call's own time.

Live: ``RR_TEST_PG_DSN`` (tenant A) and ``RR_AUDIT_PG_DSN_OTHER_ORG`` (tenant
B); skipped without them. Run at 15 and 30 million elements (30 million is
about 57 MiB as compact JSON: under the frame), so B's worst can be compared
across the list's size.
"""

from __future__ import annotations

import json
import os
import threading
import time

import sys

import pytest


@pytest.fixture(autouse=True)
def _switch_interval():
    """``RR_AUDIT_SWITCH_INTERVAL_MS``: the server's sys.setswitchinterval for this test (Status: RR_SWITCH_INTERVAL_MS), restored after."""
    before = sys.getswitchinterval()
    ms = os.environ.get('RR_AUDIT_SWITCH_INTERVAL_MS')
    if ms:
        sys.setswitchinterval(float(ms) / 1000)
    yield
    sys.setswitchinterval(before)


def _backend(dsn: str, org: str, key: str):
    from ai.egress.doors.database import DatabaseBackend
    from ai.egress.doors.targets import Target

    return DatabaseBackend(Target(key=key, kind='org', owner_id=org, org_id=org, dialect='postgresql', url=dsn))


#: The door's own work alone (no frame parse): 1.0 s, R496's acceptance bar (Status, 2026-12-05). The end-to-end
#: bar (2.5 s) is test_fairness_frame_path.py's.
_BAR = 1.0

#: Why this test is expected to fail today (non-strict: it reports when it starts passing).
_R496 = (
    "R496 (HIGH, Rod's architecture decision: a process pool for the door's CPU work and frame parse, or doors in a "
    "process of their own): the door's per-call work on a frame-sized list runs on the server's GIL. Measured on "
    "4a7a0576b1, Windows, 2026-12-05: another tenant's worst read 0.80-0.82 s at a 1 ms switch interval, "
    '1.45-1.81 s at 5 ms'
)


@pytest.mark.xfail(strict=False, reason=_R496)
@pytest.mark.parametrize('count', [15_000_000, 30_000_000])
def test_one_tenants_huge_parameter_does_not_stall_another_orgs_reads(count):
    """B's worst read latency stays under 2.5 s while A's one call with a (half-)frame-sized parameter runs."""
    dsn_a = os.environ.get('RR_TEST_PG_DSN')
    dsn_b = os.environ.get('RR_AUDIT_PG_DSN_OTHER_ORG')
    if not dsn_a or not dsn_b:
        pytest.skip('Set RR_TEST_PG_DSN (tenant A) and RR_AUDIT_PG_DSN_OTHER_ORG (tenant B, another org)')
    from ai.egress.doors import MAX_FRAME

    values = [0] * count
    frame = len(
        # The doors' frames are compact JSON (ai.egress.doors: separators=(',', ':'))
        json.dumps(
            {'op': 'execute', 'args': {'sql': 'SELECT cardinality($1::int[]) AS n', 'params': [values]}},
            separators=(',', ':'),
        )
    )
    assert frame < MAX_FRAME, f'the call would not fit a frame ({frame} >= {MAX_FRAME})'

    a, b = _backend(dsn_a, 'org-a', 'audit:a'), _backend(dsn_b, 'org-b', 'audit:b')
    b.call('read', {'sql': 'SELECT 1 AS one'}, None)  # warm B's path
    latencies, done = [], threading.Event()

    def reader():
        while not done.is_set():
            start = time.perf_counter()
            b.call('read', {'sql': 'SELECT 1 AS one'}, None)
            latencies.append(time.perf_counter() - start)

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    time.sleep(0.5)
    start = time.perf_counter()
    try:
        outcome = a.call('execute', {'sql': 'SELECT cardinality($1::int[]) AS n', 'params': [values]}, None)[0]
        outcome = str(outcome)[:200]
    except Exception as exc:  # a refusal is a fine answer; its words are reported
        outcome = f'{type(exc).__name__}: {str(exc)[:200]}'
    a_time = time.perf_counter() - start
    time.sleep(0.5)
    done.set()
    thread.join(30)
    a.close()
    b.close()
    worst = max(latencies) if latencies else float('inf')
    print(f'\nA ({count} elements, frame {frame / 2**20:.1f} MiB): {a_time:.1f}s -> {outcome}')
    print(f'B: {len(latencies)} reads, worst {worst:.2f}s, median {sorted(latencies)[len(latencies) // 2]:.3f}s')
    assert worst < _BAR, f"tenant B's read waited {worst:.1f}s while tenant A's one call ran {a_time:.1f}s"
