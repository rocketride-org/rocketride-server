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
Live tests of ai.egress.doors.pg_gate on ``RR_TEST_PG_DSN``, mirroring Egres's proofs (327 Round 2).

Skipped without the variable. Each runs the real psycopg2 through a gate
on the live server: 30,000 notifications, 10^6 notices, COPY TO STDOUT of
300 MiB, and a cancel that is lost and then the sever, with the backend
gone from pg_stat_activity.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Dict, Tuple

import pytest

from ai.egress.doors.graph import shut_socket
from ai.egress.doors.memory import DoorMemory
from ai.egress.doors.pg_gate import MAX_CYCLE_NOTICES, libpq_timeout, open_gate

psycopg2 = pytest.importorskip('psycopg2')


@pytest.fixture
def live():
    """``connect()``: psycopg2 through a gate on ``RR_TEST_PG_DSN``, and an admin connection; skipped without it."""
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN to run the PostgreSQL gate against a live server')
    opened = []

    def connect() -> Tuple[Any, Any]:
        gate = open_gate(dsn, connect_timeout=10, party='live', memory=DoorMemory())
        conn = psycopg2.connect(connect_timeout=libpq_timeout(gate), **gate.libpq_params())
        conn.autocommit = True
        opened.append((conn, gate))
        return conn, gate

    admin = psycopg2.connect(dsn)
    admin.autocommit = True
    yield connect, admin
    for conn, gate in opened:
        try:
            conn.close()
        except Exception:
            pass
        gate.close()
    admin.close()


def test_live_notifications_are_never_delivered_and_notify_still_sends(live):
    connect, admin = live
    conn, gate = connect()
    cur = conn.cursor()
    cur.execute('LISTEN rr_gate_live')
    cur.execute(
        "SELECT count(pg_catalog.pg_notify('rr_gate_live', pg_catalog.repeat('p', 7900))) "
        'FROM pg_catalog.generate_series(1, 30000)'
    )
    assert cur.fetchone()[0] == 30000
    cur.execute('SELECT 1')
    conn.poll()
    assert conn.notifies == [] and gate.alive
    # NOTIFY still sends: another listener, not through a gate, receives it
    with admin.cursor() as other:
        other.execute('LISTEN rr_gate_live_out')
    cur.execute("NOTIFY rr_gate_live_out, 'hello'")
    deadline = time.monotonic() + 5
    while not admin.notifies and time.monotonic() < deadline:
        admin.poll()
        time.sleep(0.05)
    assert admin.notifies and admin.notifies[0].payload == 'hello'


def test_live_a_million_notices_leave_the_statement_whole_and_the_first_64(live):
    connect, _ = live
    conn, gate = connect()
    cur = conn.cursor()
    cur.execute("DO $$ BEGIN FOR i IN 1..1000000 LOOP RAISE NOTICE 'n%', i; END LOOP; END $$")
    texts = [text.strip() for text in conn.notices]
    assert 0 < len(texts) <= MAX_CYCLE_NOTICES
    assert all(int(text.rsplit('n', 1)[1]) <= MAX_CYCLE_NOTICES for text in texts)
    cur.execute('SELECT 1')
    assert cur.fetchone() == (1,) and gate.alive


class _Sink:
    """A file that takes and drops what COPY writes, counting it: the client reads the whole stream."""

    def __init__(self):
        self.size = 0

    def write(self, data):
        self.size += len(data)
        return len(data)


def test_live_copy_to_stdout_of_300_mib_closes_the_session(live):
    # The client READS the stream (copy_expert): psycopg2's execute refuses COPY TO at CopyOutResponse and stops
    # reading, so the stream stalls on backpressure below the budget and nothing passes it (the door itself refuses
    # COPY TO STDOUT before sending, statements.CLIENT_COPY_REFUSAL; this is the gate's own backstop)
    connect, admin = live
    conn, gate = connect()
    sink = _Sink()
    with pytest.raises(psycopg2.Error):
        conn.cursor().copy_expert(
            "COPY (SELECT pg_catalog.repeat('x', 1048576) FROM pg_catalog.generate_series(1, 300)) TO STDOUT", sink
        )
    assert sink.size < 300 * 1048576
    deadline = time.monotonic() + 30
    while gate.alive and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not gate.alive
    with pytest.raises(psycopg2.Error):
        conn.cursor().execute('SELECT 1')


def test_live_a_lost_cancel_then_the_sever_ends_the_backend(live):
    connect, admin = live
    conn, gate = connect()
    cur = conn.cursor()
    try:
        cur.execute("SET client_connection_check_interval = '1s'")
    except psycopg2.Error:
        pytest.skip('the server has no client_connection_check_interval it can set (before 14, or on Windows)')
    cur.execute('SELECT pg_catalog.pg_backend_pid()')
    pid = cur.fetchone()[0]
    box: Dict[str, Any] = {}

    def sleep() -> None:
        try:
            conn.cursor().execute('SELECT pg_catalog.pg_sleep(60)')
        except Exception as caught:  # noqa: BLE001 - the test reads what came back
            box['error'] = caught

    thread = threading.Thread(target=sleep)
    thread.start()
    time.sleep(0.5)
    # The cancel is lost (never sent); the door's sever shuts libpq's socket, and the gate closes upstream
    severed = time.monotonic()
    shut_socket(conn)
    gate.close()
    thread.join(10)
    assert isinstance(box.get('error'), psycopg2.Error)
    while time.monotonic() - severed < 1 + 1 + 2:
        with admin.cursor() as check:
            check.execute('SELECT count(*) FROM pg_catalog.pg_stat_activity WHERE pid = %s', (pid,))
            if check.fetchone()[0] == 0:
                return
        time.sleep(0.1)
    raise AssertionError('the backend is still there past client_connection_check_interval and a second')
