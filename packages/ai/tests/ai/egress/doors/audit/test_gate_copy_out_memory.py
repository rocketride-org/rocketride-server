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
Doors audit, section 3 item 11 and area C: what the PROCESS holds for a COPY TO STDOUT, a NOTIFY flood and notices.

The claim (pg_gate, 327): none of these can make the driver hold hundreds of
MiB; COPY OUT over the budget closes the session. The existing live test
(test_pg_gate_live.py) checks only the gate's ``alive`` flag, which failed on
2482e0f8c2 (the gate stayed alive past its 30 s deadline). This measures the
process's peak working set (Windows) or peak RSS, from a fresh process (run
each test alone with ``-k``), against the reply budget.

Live: ``RR_TEST_PG_DSN``; skipped without it.
"""

from __future__ import annotations

import os
import threading
import time

import pytest

psycopg2 = pytest.importorskip('psycopg2')

#: Run serially: under xdist, one worker's COPY backend shows in another's backend count (same role; Proxy)
pytestmark = pytest.mark.xdist_group('doors-audit-copy')


def _peak() -> int:
    psutil = pytest.importorskip('psutil')
    info = psutil.Process().memory_info()
    peak = getattr(info, 'peak_wset', None)
    if peak is not None:
        return peak
    import resource

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024


def _rss() -> int:
    return pytest.importorskip('psutil').Process().memory_info().rss


@pytest.fixture
def gated():
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN')
    from ai.egress.doors.memory import DoorMemory
    from ai.egress.doors.pg_gate import libpq_timeout, open_gate

    gate = open_gate(dsn, connect_timeout=10, party='audit', memory=DoorMemory())
    conn = psycopg2.connect(connect_timeout=libpq_timeout(gate), **gate.libpq_params())
    conn.autocommit = True
    yield conn, gate
    try:
        conn.close()
    except Exception:
        pass
    gate.close()


#: The bound: the reply budget (64 MiB) plus room for the interpreter's own churn.
_BOUND = 160 * 1024 * 1024


@pytest.mark.parametrize('mib', [300, 1000])
def test_copy_to_stdout_never_makes_the_process_hold_its_data(gated, mib):
    """COPY of ``mib`` MiB TO STDOUT through the gate: the process peak grows by far less than the data."""
    from ai.egress.doors.backend import MAX_RESULT_BYTES

    conn, gate = gated
    samples, done = [], threading.Event()

    def sample():
        while not done.is_set():
            samples.append(_rss())
            time.sleep(0.05)

    class _Sink:
        """A file that counts what it is given and keeps none of it: the client READS the stream (Proxy)."""

        received = 0

        def write(self, data):
            _Sink.received += len(data)
            return len(data)

    sampler = threading.Thread(target=sample, daemon=True)
    base_rss, base_peak = _rss(), _peak()
    sampler.start()
    start = time.monotonic()
    outcome = 'no error'
    # psycopg2's execute() refuses COPY TO at CopyOutResponse and then stops reading, so the stream stalls on
    # backpressure below the gate's budget and the gate never has to act: copy_expert reads it, as a client would
    try:
        conn.cursor().copy_expert(
            f"COPY (SELECT pg_catalog.repeat('x', 1048576) FROM pg_catalog.generate_series(1, {mib})) TO STDOUT",
            _Sink(),
        )
    except psycopg2.Error as exc:
        outcome = f'{type(exc).__name__}: {str(exc).strip()[:160]}'
    took = time.monotonic() - start
    deadline = time.monotonic() + 30
    while gate.alive and time.monotonic() < deadline:
        time.sleep(0.1)
    done.set()
    sampler.join(5)
    grew_peak = _peak() - base_peak
    grew_rss = max(samples, default=base_rss) - base_rss
    print(
        f'\nCOPY {mib} MiB: {outcome} after {took:.1f}s; gate alive after +30 s: {gate.alive}; '
        f'peak grew {grew_peak / 2**20:.0f} MiB, sampled RSS grew {grew_rss / 2**20:.0f} MiB '
        f'(reply budget {MAX_RESULT_BYTES / 2**20:.0f} MiB); the client received {_Sink.received / 2**20:.0f} MiB'
    )
    assert _Sink.received < mib * 1048576, f'the whole {mib} MiB COPY reached the client past the gate'
    assert max(grew_peak, grew_rss) < _BOUND, (
        f'the process held {max(grew_peak, grew_rss) / 2**20:.0f} MiB for a {mib} MiB COPY'
    )
    assert not gate.alive, 'the session lived past the budget (the claim: COPY OUT over the budget closes it)'


def _backends(dsn_admin, user):
    conn = psycopg2.connect(dsn_admin)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM pg_catalog.pg_stat_activity WHERE usename = %s AND query ILIKE 'COPY (SELECT%%'",
                (user,),
            )
            return cur.fetchone()[0]
    finally:
        conn.close()


@pytest.mark.parametrize('in_transaction', [False, True])
def test_a_nodes_copy_to_stdout_leaves_no_backend_wedged_and_the_handle_working(in_transaction):
    """Through the door: COPY TO STDOUT is answered; the handle's next call works; no backend stays in the COPY."""
    dsn = os.environ.get('RR_TEST_PG_DSN')
    admin = os.environ.get('RR_AUDIT_PG_ADMIN_DSN')
    if not dsn or not admin:
        pytest.skip('Set RR_TEST_PG_DSN (tenant) and RR_AUDIT_PG_ADMIN_DSN (a role that reads pg_stat_activity)')
    from sqlalchemy.engine import make_url

    from ai.egress.doors.database import DatabaseBackend
    from ai.egress.doors.targets import Target

    user = make_url(dsn).username
    door = DatabaseBackend(
        Target(key='audit:copy', kind='org', owner_id='o', org_id='o', dialect='postgresql', url=dsn)
    )
    told, ended, after = '', '', ''

    def step(op, args):
        try:
            door.call(op, args, None)
            return 'answered'
        except Exception as exc:  # the door's words are the answer under test
            return f'{type(exc).__name__}[{getattr(exc, "kind", "")}]: {str(exc)[:160]}'

    try:
        if in_transaction:
            door.call('begin', {}, None)
        told = step(
            'execute',
            {'sql': "COPY (SELECT pg_catalog.repeat('x', 1048576) FROM pg_catalog.generate_series(1, 300)) TO STDOUT"},
        )
        if in_transaction:
            ended = step('rollback', {})
        try:
            after = str(door.call('read', {'sql': 'SELECT 1 AS one'}, None)[0].get('rows'))
        except Exception as exc:
            after = f'{type(exc).__name__}: {str(exc)[:160]}'
        time.sleep(2)
        wedged = _backends(admin, user)
    finally:
        door.close()
    time.sleep(2)
    left = _backends(admin, user)
    print(
        f'\nin_transaction={in_transaction}: COPY told {told!r}; rollback told {ended!r}; next read {after!r}; '
        f'COPY backends while open {wedged}, after close {left}'
    )
    assert 'one' in after, f'the handle did not work after the COPY: {after}'
    assert wedged == 0, f'{wedged} backend(s) stayed in the COPY while the handle lived'
    assert left == 0
    # Exact state (claim 6): the gate closed the session, so the transaction IS rolled back; a rollback says
    # so (answered, or the 'lost' kind commit uses), never a bare driver failure of kind 'query'
    if in_transaction:
        assert ended == 'answered' or '[lost]' in ended, f'rollback after the session was closed told: {ended}'
