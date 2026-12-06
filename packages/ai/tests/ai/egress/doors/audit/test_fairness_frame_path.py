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
Doors audit, area D (DA-11, end to end): one tenant's frame-sized parameter through the REAL frame path.

The in-process test (test_fairness_wire_check_cpu.py) measures the door's own
work. This one sends real frames over a socket to the doors service's own
listener (``DoorsService.serve``), so the server parses the frame
(``decode_message``) and runs the operation on its workers on a real
``DatabaseBackend``, as a task engine's request is served. Tenant A (engine
e1, org-1) sends ONE ``gw.db.execute`` whose single parameter is an int[] of
30 million zeros (a frame of about 57 MiB, under MAX_FRAME); tenant B (engine
e2, org-2, another database) reads ``SELECT 1`` in a loop on its own
connection meanwhile. Both clients are threads with blocking sockets, and A's
frame is encoded before B starts timing, so what B waits on is the server.

The bar (Status, 2026-12-05 17:20, row R496): B's worst read under 2.5 s, one
frame's parse (~1.8 s, GIL held) being the accepted floor.

Live: ``RR_TEST_PG_DSN`` (tenant A's database) and ``RR_AUDIT_PG_DSN_OTHER_ORG``
(tenant B's); skipped without them.
"""

from __future__ import annotations

import asyncio
import os
import socket
import threading
import time
from typing import Any, Dict, List, Optional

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


from ai.account.models import AccountInfo
from ai.egress.doors import decode_message, encode_message, frame_length
from ai.egress.doors.targets import Target, TargetResolver
from tests.ai.egress.doors.test_service import FakeAccount, FakeEngine, FakeIdentity, _control

_BAR = 2.5

#: Why this test is expected to fail today (non-strict: it reports when it starts passing).
_R496 = (
    "R496 (HIGH, Rod's architecture decision: a process pool for the door's CPU work and frame parse, or doors in a "
    "process of their own): the frame parse and the door's per-call work run on the server's GIL. Measured on "
    "4a7a0576b1, Windows, 2026-12-05: another tenant's worst read 2.71 s at a 5 ms switch interval and 2.89 s at "
    '1 ms; decode_message of the 57.2 MiB frame alone 1.81-2.08 s'
)

ALICE = AccountInfo(userId='alice', organization={'id': 'org-1', 'name': 'org-1', 'permissions': [], 'teams': []})
BOB = AccountInfo(userId='bob', organization={'id': 'org-2', 'name': 'org-2', 'permissions': [], 'teams': []})


class _OrgResolver(TargetResolver):
    """Each org's database: org-1 is tenant A's DSN, org-2 tenant B's."""

    def __init__(self, dsns: Dict[str, str]) -> None:
        super().__init__(environ={}, root=lambda: '.')
        self._dsns = dsns

    async def target_for(self, account: Any, scope: Any, *, create: bool = True) -> Target:
        org = scope.org_id
        return Target(
            key=f'audit:{org}', kind='org', owner_id=org, org_id=org, dialect='postgresql', url=self._dsns[org]
        )


class _Client:
    """One engine's connection to the doors listener: blocking frames, one reply per request."""

    def __init__(self, port: int, token: str) -> None:
        self._sock = socket.create_connection(('127.0.0.1', port), timeout=600)
        self._seq = 0
        assert self.ask('gw.hello', {'token': token})['success']

    def send_raw(self, data: bytes) -> Dict[str, Any]:
        self._sock.sendall(data)
        return self._read()

    def ask(self, command: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        self._seq += 1
        return self.send_raw(encode_message({'seq': self._seq, 'command': command, 'arguments': arguments}))

    def frame(self, command: str, arguments: Dict[str, Any]) -> bytes:
        self._seq += 1
        return encode_message({'seq': self._seq, 'command': command, 'arguments': arguments})

    def _read(self) -> Dict[str, Any]:
        head = self._recv(4)
        return decode_message(self._recv(frame_length(head)))[0]

    def _recv(self, n: int) -> bytes:
        buf = b''
        while len(buf) < n:
            chunk = self._sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError('the listener closed the connection')
            buf += chunk
        return buf

    def close(self) -> None:
        self._sock.close()


@pytest.mark.xfail(strict=False, reason=_R496)
def test_a_frame_sized_parameter_through_the_frame_path_keeps_another_orgs_reads_within_one_parse():
    """B's worst read stays under 2.5 s while A's one 57 MiB request is parsed and served end to end."""
    dsn_a, dsn_b = os.environ.get('RR_TEST_PG_DSN'), os.environ.get('RR_AUDIT_PG_DSN_OTHER_ORG')
    if not dsn_a or not dsn_b:
        pytest.skip('Set RR_TEST_PG_DSN (tenant A) and RR_AUDIT_PG_DSN_OTHER_ORG (tenant B)')
    from ai.egress.doors.database import DatabaseBackend
    from ai.egress.doors.service import DoorsService

    engines = {'e1': FakeEngine(), 'e2': FakeEngine()}
    engines['e1'].admit('a1', _control(), ALICE)
    engines['e2'].admit('b1', _control(control_id='=control/bbbb', key='=control/bbbb'), BOB)
    loop = asyncio.new_event_loop()
    service: Optional[DoorsService] = None
    ready, port_box = threading.Event(), []

    def run_loop():
        nonlocal service
        asyncio.set_event_loop(loop)
        service = DoorsService(
            identity=FakeIdentity(),
            engine_of=engines.get,
            account=FakeAccount(limits={}),
            resolver=_OrgResolver({'org-1': dsn_a, 'org-2': dsn_b}),
            backends={'database': DatabaseBackend},
        )
        server = loop.run_until_complete(asyncio.start_server(service.serve, '127.0.0.1', 0))
        port_box.append(server.sockets[0].getsockname()[1])
        ready.set()
        loop.run_forever()
        server.close()

    thread = threading.Thread(target=run_loop, daemon=True)
    thread.start()
    assert ready.wait(30)
    port = port_box[0]

    a, b = _Client(port, 'token-1'), _Client(port, 'token-2')
    ha = a.ask('gw.open', {'instance': 'i1', 'correlationId': 'a1', 'door': 'database'})['body']['handle']
    hb = b.ask('gw.open', {'instance': 'i1', 'correlationId': 'b1', 'door': 'database'})['body']['handle']
    assert b.ask('gw.db.read', {'correlationId': 'b1', 'handle': hb, 'sql': 'SELECT 1 AS one'})['success']

    # A's frame is built BEFORE B starts timing: the client's own encoding is the engine's cost, never the server's
    huge = a.frame(
        'gw.db.execute',
        {
            'correlationId': 'a1',
            'handle': ha,
            'sql': 'SELECT cardinality($1::int[]) AS n',
            'params': [[0] * 30_000_000],
        },
    )
    latencies: List[float] = []
    done = threading.Event()

    def reader():
        while not done.is_set():
            t = time.perf_counter()
            reply = b.ask('gw.db.read', {'correlationId': 'b1', 'handle': hb, 'sql': 'SELECT 1 AS one'})
            latencies.append(time.perf_counter() - t)
            assert reply['success'], reply

    reading = threading.Thread(target=reader, daemon=True)
    reading.start()
    time.sleep(0.5)
    t = time.perf_counter()
    reply = a.send_raw(huge)
    a_time = time.perf_counter() - t
    time.sleep(0.5)
    done.set()
    reading.join(60)
    a.close()
    b.close()
    loop.call_soon_threadsafe(loop.stop)
    thread.join(30)
    worst = max(latencies) if latencies else float('inf')
    outcome = (
        'answered' if reply.get('success') else str(reply.get('body', {}).get('error') or reply.get('message'))[:160]
    )
    print(
        f'\nA: frame {len(huge) / 2**20:.1f} MiB, {a_time:.1f}s -> {outcome}\n'
        f'B: {len(latencies)} reads, worst {worst:.2f}s, median {sorted(latencies)[len(latencies) // 2]:.3f}s'
    )
    assert worst < _BAR, f"tenant B's read waited {worst:.2f}s through the frame path (bar {_BAR} s)"
