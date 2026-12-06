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
327j: every exit a door's reply takes gives its bytes back to the byte pool explicitly, never at its collection.

A reply that counts its bytes (:class:`~ai.egress.doors.charge.Reply`) gave
them back when its frame was written, or when it was garbage-collected. Under
load a collection is late, and anything that keeps a reference (a traceback,
a log record, a test) keeps the bytes counted: other tenants are refused for
memory the process no longer holds. Here the backend keeps a reference to
every reply it returns, so only an explicit release can give the bytes back:

- the handler fails after the reply is built (its pages refused, past the
  binding's cap);
- the operation's wait is cancelled (the stop, a handle's close) and the
  backend's reply comes back to no one;
- the in-process ``answer()`` hands the reply to its caller;
- the connection drops under the reply's frame (the write's own release).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional, Tuple

from ai.egress.doors import service as service_module
from ai.egress.doors.charge import Charge, Reply
from ai.egress.doors.memory import DoorMemory
from ai.egress.identity import EngineRef

from .test_service import FakeBackend, Rig

#: The bytes each charged reply counts.
_CHARGE = 50_000


def _charged_rig(tmp_path: Any, monkeypatch: Any, **options: Any) -> Tuple[Rig, DoorMemory, List[Any]]:
    """
    A service whose backend answers ``charged`` with a reply counting :data:`_CHARGE` bytes under its target's parties.

    ``charged_block`` waits on the rig's gate first. Every reply returned is kept in the list returned, so nothing
    but an explicit release gives its bytes back.
    """
    pool = DoorMemory(10 * 1024 * 1024)
    rig = Rig(tmp_path, memory=pool, **options)
    kept: List[Any] = []
    plain = FakeBackend.call

    def call(self: FakeBackend, op: str, args: Dict[str, Any], data: Optional[bytes]) -> Any:
        if op not in ('charged', 'charged_block'):
            return plain(self, op, args, data)
        self.calls.append((op, args, data))
        if op == 'charged_block':
            self.rig.blocked.append(self)
            self.rig.gate.wait(10)
        target = self.target
        party, person, owner = target.org_id, target.person or '', target.owner or ''
        assert pool.reserve_parked(party, _CHARGE, person=person, owner=owner)
        rows = [{'n': i, 'text': 'x' * int(args.get('width', 10))} for i in range(int(args.get('count', 1)))]
        reply = Reply.of({'columns': ['n', 'text'], 'rows': rows}, Charge(pool, party, person, owner, _CHARGE))
        kept.append(reply)
        return reply, None

    monkeypatch.setattr(FakeBackend, 'call', call)
    return rig, pool, kept


def _until(check: Any, seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, 'timed out'
        time.sleep(0.01)


def test_a_reply_whose_pages_are_refused_gives_its_bytes_back_at_once(tmp_path, monkeypatch):
    # The handler fails after the reply is built: its pages past the binding's cap (PARKED_REFUSAL)
    async def run():
        rig, pool, kept = _charged_rig(tmp_path, monkeypatch, page_bytes=1000, max_binding_parked_bytes=2000)
        handle = await rig.open()
        body, _ = await rig.ask(
            'e1', 'gw.db.charged', {'correlationId': 'c1', 'handle': handle, 'count': 40, 'width': 100}
        )
        assert 'error' in body and body['error']['class'] == 'refused', body
        assert kept and pool.used == 0, pool.used
        # Its rows were let go with it
        assert kept[0] == {}

    asyncio.run(run())


def test_a_reply_that_comes_back_after_its_wait_was_cancelled_gives_its_bytes_back(tmp_path, monkeypatch):
    # The stop, or a handle's close, cancels the operation's wait; the backend's reply then comes back to no one
    async def run():
        rig, pool, kept = _charged_rig(tmp_path, monkeypatch)
        handle = await rig.open()
        task = asyncio.ensure_future(
            rig.ask('e1', 'gw.db.charged_block', {'correlationId': 'c1', 'handle': handle, 'count': 3})
        )
        await asyncio.get_running_loop().run_in_executor(None, _until, lambda: rig.blocked)
        task.cancel()
        await asyncio.sleep(0.05)
        rig.gate.set()
        try:
            await asyncio.wait_for(task, 5)
        except asyncio.CancelledError:
            pass
        await asyncio.get_running_loop().run_in_executor(None, _until, lambda: kept)
        await asyncio.sleep(0.05)
        assert pool.used == 0, pool.used

    asyncio.run(run())


def test_the_in_process_answer_gives_the_replys_bytes_back_as_it_hands_it_over(tmp_path, monkeypatch):
    # The module's answer() writes no frame: handing the body to its caller is its write
    async def run():
        rig, pool, kept = _charged_rig(tmp_path, monkeypatch)
        handle = await rig.open()
        service_module.install(rig.service, asyncio.get_running_loop())
        try:
            body, _ = await service_module.answer(
                EngineRef('e1'), 'gw.db.charged', {'correlationId': 'c1', 'handle': handle, 'count': 3}
            )
        finally:
            service_module.install(None)
        # The caller has its rows; the pool counts none of them any more
        assert len(body['rows']) == 3 and pool.used == 0, pool.used
        # The mutation pair: the service's own answer (a test's and the listener's path) keeps the charge for its writer
        body, _ = await rig.ask('e1', 'gw.db.charged', {'correlationId': 'c1', 'handle': handle, 'count': 3})
        assert body.charge is not None and pool.used == _CHARGE

    asyncio.run(run())


def test_a_reply_whose_connection_drops_under_its_frame_gives_its_bytes_back(tmp_path, monkeypatch):
    class _Dropped:
        def write(self, piece: Any) -> None:
            pass

        async def drain(self) -> None:
            raise ConnectionResetError('gone')

        def close(self) -> None:
            pass

    async def run():
        rig, pool, kept = _charged_rig(tmp_path, monkeypatch)
        handle = await rig.open()
        request = {
            'seq': 3,
            'command': 'gw.db.charged',
            'arguments': {'correlationId': 'c1', 'handle': handle, 'count': 3},
        }
        await rig.service._serve_one(EngineRef('e1'), request, None, _Dropped(), asyncio.Lock())
        assert kept and pool.used == 0, pool.used

    asyncio.run(run())
