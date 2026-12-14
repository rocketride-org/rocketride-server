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
What the process holds for a large row never passes what the byte pool counts for it.

One case per shape (a text, a bytea, a wide json value): a cursor reads four
pages of one large row each (the caller keeps the previous page while the
next is read), then the last
page's reply is written to a socket through the listener's own writer
(``DoorsService._write``). A thread samples, every 2 ms, the process's
working set (RSS) against the pool's count (``MEMORY.used``): the working
set's growth since the start never passes the count by more than
:data:`_SLACK` (the interpreter's churn and the sampler's lag), and the
count is back to nothing once the reply is written.

Live: ``RR_TEST_PG_DSN``; skipped without it. Each case runs in a process of
its own (the slow-test step, or ``-k "<shape>"``): the bound is on the working
set's growth, which another test's memory in the same process would move.
"""

from __future__ import annotations

import asyncio
import gc
import os
import threading
import time

import pytest

#: Each case reads the whole process's working set, so it runs in a process of its own (the slow-test step)
pytestmark = pytest.mark.slow

#: How far the working set's growth may pass the pool's count at any sample: the interpreter's own churn, libpq's
#: buffer of one FETCH (charged by the gate as it arrives, given back at the next settle) and the sampler's lag.
_SLACK = 16 * 1024 * 1024

_SHAPES = {
    'text': "SELECT pg_catalog.repeat('k', 50000000) AS v FROM pg_catalog.generate_series(1, 4)",
    'bytea': "SELECT pg_catalog.decode(pg_catalog.repeat('k', 25000000), 'escape') AS v "
    'FROM pg_catalog.generate_series(1, 4)',
    'json': "SELECT pg_catalog.json_build_object('a', pg_catalog.repeat('k', 50000000)) AS v "
    'FROM pg_catalog.generate_series(1, 4)',
}


async def _write_reply(holder):
    """Write ``holder``'s one reply through the listener's writer to a loopback socket that reads and drops it."""
    from ai.egress.doors.service import DoorsService

    received = [0]

    async def sink(reader, writer):
        while True:
            chunk = await reader.read(1 << 20)
            if not chunk:
                break
            received[0] += len(chunk)
        writer.close()

    server = await asyncio.start_server(sink, '127.0.0.1', 0)
    port = server.sockets[0].getsockname()[1]
    _, writer = await asyncio.open_connection('127.0.0.1', port)
    await DoorsService._write(writer, asyncio.Lock(), {'seq': 1, 'success': True, 'message': '', 'body': holder.pop()})
    writer.close()
    await writer.wait_closed()
    for _ in range(500):
        if received[0]:
            break
        await asyncio.sleep(0.01)
    server.close()
    await server.wait_closed()
    return received[0]


def _return_large_blocks_at_once():
    """
    Make glibc map every block over 1 MiB, so a freed one goes back to the system at once.

    The bytea chunks (25 and 33 MB) can sit under glibc's dynamic mapping threshold (it rises to 32 MiB) once a first block
    has been freed; glibc then keeps them in the process after the free, and the working set reads as held. The text and
    json chunks (50 MB) are over it and come back. Nothing happens off glibc (macOS, Windows).
    """
    try:
        import ctypes

        ctypes.CDLL('libc.so.6').mallopt(-3, 1 << 20)  # M_MMAP_THRESHOLD
    except (OSError, AttributeError):
        pass  # not glibc: its allocator gives large blocks back itself


@pytest.mark.parametrize('shape', sorted(_SHAPES))
def test_a_large_rows_working_set_never_passes_what_the_pool_counts(shape):
    """Text, bytea and json: the working set's growth stays within the pool's count, from first part to the write."""
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN')
    psutil = pytest.importorskip('psutil')
    _return_large_blocks_at_once()
    from ai.egress.doors.database import DatabaseBackend
    from ai.egress.doors.memory import MEMORY
    from ai.egress.doors.targets import Target

    process = psutil.Process()
    door = DatabaseBackend(
        Target(key=f'audit:charge:{shape}', kind='org', owner_id='o', org_id='o', dialect='postgresql', url=dsn)
    )
    door.call('read', {'sql': 'SELECT 1 AS one'}, None)
    gc.collect()
    base_rss, base_used = process.memory_info().rss, MEMORY.used
    worst = {'over': 0, 'grown': 0, 'counted': 0, 'max_counted': 0}
    stop = threading.Event()

    def sample():
        while not stop.is_set():
            grown = process.memory_info().rss - base_rss
            counted = MEMORY.used - base_used
            worst['max_counted'] = max(worst['max_counted'], counted)
            if grown - counted > worst['over']:
                worst.update(over=grown - counted, grown=grown, counted=counted)
            time.sleep(0.002)

    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    outcomes = []
    try:
        opened, _ = door.call('cursor_open', {'sql': _SHAPES[shape]}, None)
        page = None
        for _ in range(4):
            try:
                page, _ = door.call('cursor_fetch', {'cursorId': opened['cursorId'], 'maxRows': 1}, None)
            except Exception as exc:  # a refusal (the party's cap) is a fine answer: the memory is under test
                outcomes.append(type(exc).__name__)
                page = None
                break
            outcomes.append(len(page.get('rows') or []))
        if page is not None:
            holder = [page]
            page = None
            assert asyncio.run(_write_reply(holder)) > 0
        gc.collect()
        time.sleep(0.05)
        left = MEMORY.used - base_used
    finally:
        stop.set()
        sampler.join()
        door.close()
    mib = 2**20
    print(
        f'\n[{shape}] pages {outcomes}; worst: grew {worst["grown"] / mib:.1f} MiB against {worst["counted"] / mib:.1f}'
        f' counted; the count peaked at {worst["max_counted"] / mib:.1f} MiB'
    )
    assert outcomes and outcomes[0] == 1, outcomes
    assert worst['max_counted'] > 0, 'the pool never counted the row'
    assert worst['over'] <= _SLACK, (
        f'[{shape}] the working set grew {worst["grown"] / mib:.1f} MiB while the pool counted '
        f'{worst["counted"] / mib:.1f} MiB'
    )
    assert left == 0, f'[{shape}] the pool still counts {left} bytes once the reply is written'
