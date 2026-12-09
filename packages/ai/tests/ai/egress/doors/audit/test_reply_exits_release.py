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
A reply that is built and never written gives its charge back at once, never at its collection; a request
larger than any share is refused at once ('oversize').

Through the real path: a real DoorsService listener, the real DatabaseBackend
on PostgreSQL, real sockets. ``Reply.__del__`` is made a no-op and the cycle
collector is off for every case here, so a charge that would only go back when
its reply is collected stays counted, and the case fails: only an explicit
release passes. Each case reads ~8 MB of rows (a charge of tens of MiB) and
checks the byte pool is back at its baseline within 2 s of the exit, with the
handle still open where the exit leaves it open (a close would give its pages
back and hide a leak).

Exits:

1. the handler fails after the reply is built: its pages refused past the
   binding's parked cap;
2. the binding ends (``service.end_binding``) while the operation's reply is
   on its way back: the wait is cancelled, the reply comes back to no one;
3. the in-process ``answer()``'s caller is cancelled while the service is
   still answering (the reply is then handed to no one);
4. the node's connection drops before it reads a one-frame reply;
5. the node's connection drops before it reads a ``gw.page`` (the page's
   charge rides that frame).

And the pool: a request one byte over the cap is refused at once (not after
the pool's wait), records ``oversize``, holds nothing, and one of exactly the
cap is granted whole (never shrunk).

Live: ``RR_TEST_PG_DSN``.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import os
import threading
import time
from typing import Any, Dict, Iterator

import pytest

from ai.account.models import AccountInfo
from ai.egress.doors import encode_message
from tests.ai.egress.doors.audit.test_memory_error_in_listener import _Client, _OneDatabase
from tests.ai.egress.doors.test_service import FakeAccount, FakeEngine, FakeIdentity, _control

#: ~8 MB of rows: 8 rows of 1,000,000 characters.
_ROWS = "SELECT g AS n, repeat('x', 1000000) AS v FROM pg_catalog.generate_series(1, 8) AS g"

#: Seconds an exit has to give its charge back: far less than any collection would be waited for.
_SETTLE = 2.0


@pytest.fixture(autouse=True)
def _no_collection(monkeypatch):
    """Only an explicit release gives a reply's charge back: no __del__, no cycle collector."""
    from ai.egress.doors import charge

    collected = {'n': 0}

    def never(self):
        # Counted only when the reply still holds its charge: one an explicit release already emptied is not a leak
        if self.charge is not None:
            collected['n'] += 1

    monkeypatch.setattr(charge.Reply, '__del__', never)
    was = gc.isenabled()
    gc.disable()
    try:
        yield collected
    finally:
        if was:
            gc.enable()


@contextlib.contextmanager
def _rig(**options: Any) -> Iterator[Dict[str, Any]]:
    """A real listener for the database door on RR_TEST_PG_DSN; yields its port, service and loop."""
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN')
    from ai.egress.doors.database import DatabaseBackend
    from ai.egress.doors.service import DoorsService

    engine = FakeEngine()
    caller = AccountInfo(userId='u0', organization={'id': 'org-x', 'name': 'org-x', 'permissions': [], 'teams': []})
    engine.admit('x0', _control(control_id='=control/x0', key='=control/x0', userId='u0', orgId='org-x'), caller)
    loop = asyncio.new_event_loop()
    ready, box = threading.Event(), {}

    def run_loop():
        asyncio.set_event_loop(loop)
        service = DoorsService(
            identity=FakeIdentity(),
            engine_of={'e1': engine}.get,
            account=FakeAccount(limits={}),
            resolver=_OneDatabase(dsn),
            backends={'database': DatabaseBackend},
            **options,
        )
        server = loop.run_until_complete(asyncio.start_server(service.serve, '127.0.0.1', 0))
        box.update(service=service, server=server, loop=loop, port=server.sockets[0].getsockname()[1])
        ready.set()
        loop.run_forever()

    thread = threading.Thread(target=run_loop, daemon=True)
    thread.start()
    assert ready.wait(30)
    try:
        yield box
    finally:
        asyncio.run_coroutine_threadsafe(box['service'].aclose(), loop).result(60)
        box['server'].close()
        loop.call_soon_threadsafe(loop.stop)
        thread.join(30)


def _used() -> int:
    from ai.egress.doors.memory import MEMORY

    return MEMORY.used


def _quiet(seconds: float = _SETTLE, still: float = 0.2) -> int:
    """
    The pool's bytes once nothing has changed them for ``still`` seconds (or after ``seconds``): a baseline.

    The pool is the process's, and the audit tests run in turn on one worker (one xdist group): a charge an earlier
    test left may still be draining when this one starts. Read then, the baseline would count it, and this case's
    own release would look like giving back more than it took. Waiting for a still pool first keeps the check exact:
    the pool ends where it started, neither above (a charge kept) nor below (a release given twice).
    """
    end = time.monotonic() + seconds
    level, since = _used(), time.monotonic()
    while time.monotonic() < end:
        time.sleep(0.02)
        now = _used()
        if now != level:
            level, since = now, time.monotonic()
        elif time.monotonic() - since >= still:
            break
    return level


def _back_to(baseline: int, seconds: float = _SETTLE) -> int:
    """The pool's bytes once back at ``baseline``, or after ``seconds``."""
    end = time.monotonic() + seconds
    while time.monotonic() < end and _used() != baseline:
        time.sleep(0.02)
    return _used()


def _open(client: _Client) -> str:
    return client.ask('gw.open', {'instance': 'i1', 'correlationId': 'x0', 'door': 'database'})['body']['handle']


def _send_only(client: _Client, command: str, arguments: Dict[str, Any]) -> None:
    """A request whose reply this client never reads."""
    client._seq += 1
    client._sock.sendall(encode_message({'seq': client._seq, 'command': command, 'arguments': arguments}))


def _late_call(monkeypatch, seconds: float, started: threading.Event) -> None:
    """DatabaseBackend.call returns its real (charged) reply ``seconds`` after the database answered it."""
    from ai.egress.doors.database import DatabaseBackend

    real = DatabaseBackend.call

    def late(self, op, args=None, data=None):
        result = real(self, op, args, data)
        if op == 'read' and 'repeat' in str((args or {}).get('sql')):
            started.set()
            time.sleep(seconds)
        return result

    monkeypatch.setattr(DatabaseBackend, 'call', late)


def _report(name: str, baseline: int, peak: int, after: int, collected: Dict[str, int]) -> None:
    mib = 1024 * 1024
    print(
        f'\n{name}: baseline {baseline / mib:.1f} MiB, while built {peak / mib:.1f} MiB, '
        f'{_SETTLE:.0f} s after the exit {after / mib:.1f} MiB; replies left to collection {collected["n"]}'
    )


# ==== 1. The handler fails after the reply is built ===================================================================


def test_a_read_whose_pages_are_refused_gives_its_charge_back_at_once(_no_collection):
    with _rig(page_bytes=1 << 20, max_binding_parked_bytes=1 << 20) as rig:
        client = _Client(rig['port'], 'token-1')
        try:
            handle = _open(client)
            baseline = _quiet()
            reply = client.ask('gw.db.read', {'correlationId': 'x0', 'handle': handle, 'sql': _ROWS})
            after = _back_to(baseline)
            still = client.ask('gw.db.read', {'correlationId': 'x0', 'handle': handle, 'sql': 'SELECT 1 AS one'})
        finally:
            client.close()
    _report('pages refused', baseline, 0, after, _no_collection)
    assert not reply.get('success'), f'the pages were not refused: {str(reply)[:200]}'
    assert after == baseline, f'{(after - baseline) >> 20} MiB still counted after the pages were refused'
    assert still.get('success'), still


# ==== 2. The binding ends while the reply is on its way back ==========================================================


def test_a_reply_that_comes_back_after_its_binding_ended_gives_its_charge_back(monkeypatch, _no_collection):
    started = threading.Event()
    _late_call(monkeypatch, 2.0, started)
    with _rig(page_bytes=64 << 20) as rig:
        client = _Client(rig['port'], 'token-1')
        try:
            handle = _open(client)
            baseline = _quiet()
            _send_only(client, 'gw.db.read', {'correlationId': 'x0', 'handle': handle, 'sql': _ROWS})
            assert started.wait(60), 'the read never answered'
            peak = _used()
            rig['loop'].call_soon_threadsafe(rig['service'].end_binding_now, 'e1', 'x0')
            # The node reads on (a reply waiting on a node that does not read stays counted until its frame is written:
            # backpressure, not this exit): what it is answered tells whether the end cancelled the wait
            from ai.egress.doors import decode_message, frame_length

            answered = decode_message(client._recv(frame_length(client._recv(4))))[0]
            said = 'rows' if answered.get('success') else str(((answered.get('body') or {}).get('error') or {}))[:160]
            print(f'\nthe read after the end was answered: {said}')
            after = _back_to(baseline)
            handles = [h for h in list(rig['service']._handles.values()) if h.correlation_id == 'x0']
        finally:
            client.close()
    _report('binding ended under the reply', baseline, peak, after, _no_collection)
    assert peak > baseline, 'the read was never charged: the case proves nothing'
    assert not handles, 'the binding still has handles'
    assert after == baseline, f'{(after - baseline) >> 20} MiB still counted after the binding ended'


# ==== 3. The in-process answer's caller is cancelled ==================================================================


def test_an_in_process_answer_whose_caller_left_gives_its_charge_back(monkeypatch, _no_collection):
    from ai.egress.doors import service as service_module
    from ai.egress.identity import EngineRef

    started = threading.Event()
    _late_call(monkeypatch, 1.5, started)
    with _rig(page_bytes=64 << 20) as rig:
        service_module.install(rig['service'], rig['loop'])
        client = _Client(rig['port'], 'token-1')
        try:
            handle = _open(client)
            baseline = _quiet()

            async def caller():
                task = asyncio.ensure_future(
                    service_module.answer(
                        EngineRef('e1'), 'gw.db.read', {'correlationId': 'x0', 'handle': handle, 'sql': _ROWS}
                    )
                )
                await asyncio.get_running_loop().run_in_executor(None, started.wait, 60)
                peak = _used()
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
                return peak

            peak = asyncio.run(caller())  # its own loop: answer() crosses to the service's loop
            time.sleep(2.0)  # the service finishes the answer no one waits for
            after = _back_to(baseline)
            still = client.ask('gw.db.read', {'correlationId': 'x0', 'handle': handle, 'sql': 'SELECT 1 AS one'})
        finally:
            client.close()
            service_module.install(None)
    _report('in-process caller left', baseline, peak, after, _no_collection)
    assert peak > baseline, 'the read was never charged: the case proves nothing'
    assert after == baseline, f'{(after - baseline) >> 20} MiB still counted after the caller left'
    assert still.get('success'), still


# ==== 4, 5. The connection drops under the frame ======================================================================


def test_a_one_frame_reply_whose_node_vanished_gives_its_charge_back(_no_collection):
    with _rig(page_bytes=64 << 20) as rig:
        client = _Client(rig['port'], 'token-1')
        handle = _open(client)
        baseline = _quiet()
        _send_only(client, 'gw.db.read', {'correlationId': 'x0', 'handle': handle, 'sql': _ROWS})
        client.close()
        time.sleep(1.0)
        after = _back_to(baseline)
        handles = [h for h in list(rig['service']._handles.values()) if h.correlation_id == 'x0']
    _report('one frame, node vanished', baseline, 0, after, _no_collection)
    assert handles, 'the handle went with the connection: the case no longer isolates the write'
    assert after == baseline, f'{(after - baseline) >> 20} MiB still counted after the frame was lost'


def test_a_page_whose_node_vanished_gives_its_charge_back(_no_collection):
    with _rig(page_bytes=3 << 20) as rig:
        client = _Client(rig['port'], 'token-1')
        handle = _open(client)
        baseline = _quiet()
        first = client.ask('gw.db.read', {'correlationId': 'x0', 'handle': handle, 'sql': _ROWS})
        assert first.get('success') and first['body'].get('cursor'), str(first)[:200]
        parked = _used()
        _send_only(client, 'gw.page', {'correlationId': 'x0', 'handle': handle, 'cursor': first['body']['cursor']})
        client.close()
        time.sleep(1.0)
        after = _used()
        service = rig['service']
        on_handles = sum(h.parked for h in list(service._handles.values()) if h.correlation_id == 'x0')
    mib = 1024 * 1024
    print(
        f'\ngw.page, node vanished: baseline {baseline / mib:.1f} MiB, parked {parked / mib:.1f} MiB before; after {after / mib:.1f} MiB in the pool, '
        f'{on_handles / mib:.1f} MiB still parked on the handle; replies left to collection {_no_collection["n"]}'
    )
    # Whether the write failed (the pages after it dropped) or landed in a buffer no one reads (the rest still
    # parked until their TTL), the pool counts exactly what is still parked: the page's own charge went with its frame
    assert parked > baseline, 'nothing was parked: the case proves nothing'
    assert after - baseline == on_handles, (
        f'{(after - baseline - on_handles) >> 20} MiB counted beyond the {on_handles >> 20} MiB still parked'
    )


# ==== The pool: oversize ==============================================================================================


def test_a_request_one_byte_over_the_cap_is_refused_at_once_and_one_at_the_cap_is_granted_whole():
    from ai.egress.doors.memory import LIMIT_OVERSIZE, DoorMemory, Holder

    pool = DoorMemory(1152 * 1024 * 1024)
    cap = min(pool.cap, pool.capacity)

    async def run():
        over = Holder('org-o', person='p', owner='user/o')
        start = time.monotonic()
        granted = await pool.reserve(over, cap + 1, time.monotonic() + 30)
        waited = time.monotonic() - start
        over_limit, held_over = over.limit, pool.used
        whole = Holder('org-w', person='q', owner='user/w')
        took = await pool.reserve(whole, cap, time.monotonic() + 30)
        held_whole = pool.used
        pool.release(whole)
        return granted, waited, over_limit, held_over, took, held_whole

    granted, waited, over_limit, held_over, took, held_whole = asyncio.run(run())
    print(
        f'\ncap {cap >> 20} MiB: cap+1 granted {granted} after {waited:.3f}s, limit {over_limit!r}, pool held '
        f'{held_over}; cap granted {took}, pool held {held_whole >> 20} MiB'
    )
    assert not granted and waited < 0.5, f'an over-cap request waited {waited:.2f}s (granted {granted})'
    assert over_limit == LIMIT_OVERSIZE and held_over == 0, (over_limit, held_over)
    assert took and held_whole == cap, f'a request of exactly the cap held {held_whole} of {cap}'
