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
Doors audit, DA-28's remainder (0d173823f5, Status 11:1x): a refusal raised mid-fetch pins nothing it refused.

On 0d173823f5 a graph value too large to shape is refused and its charge given
back, but the raw row it fetched stays alive in the refusal's traceback (its
frames' locals), in a cycle through the asyncio future holding the exception:
34 MiB per refusal, uncharged, until the cycle collector runs. The fix is meant
for every door, so each door's mid-fetch refusals are here:

- graph: a value too large to shape (``UNWIND range(1, 4000000) ... collect``);
- database: a reply past the 64 MiB result cap; one value past the party's cap
  (``oversize``); a byte-pool wait that times out (the org's cap held, the pool
  wait at its floor);
- vector: rows past the vector door's cap (600 x 16,000-dimension embeddings).

Through the real listener (the cycle forms where a door's failure becomes its
reply). The cycle collector is off; after a warm-up call of the same door, the
refusal is asked for and read, and 0.5 s later the byte pool and the Python
bytes tracemalloc traces must both be back within a few MiB of before. The
bytes after a ``gc.collect()`` are printed beside them: what only a collection
gives back.

Live: ``RR_TEST_PG_DSN`` (with pgvector for the vector case), ``RR_AUDIT_GRAPH_DSN_A``. The pool-wait case wants
``RR_DOORS_POOL_WAIT=0.5`` in the environment (read when the pool is built); one case per process.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import gc
import os
import random
import struct
import threading
import time
import tracemalloc
from typing import Any, Callable, Dict, Iterator, Optional

import pytest

from ai.account.models import AccountInfo
from tests.ai.egress.doors.audit.test_memory_error_in_listener import _Client, _OneDatabase
from tests.ai.egress.doors.test_service import FakeAccount, FakeEngine, FakeIdentity, _control

_MIB = 1024 * 1024

#: What may stay counted in the pool, and traced in Python, after a refusal: noise, never a row.
_POOL_SLACK = 4 * _MIB
_TRACED_SLACK = 8 * _MIB


@contextlib.contextmanager
def _rig(resolver: Any, backends: Dict[str, Any]) -> Iterator[Dict[str, Any]]:
    """A real listener with ``backends``, its engine admitting binding p0 of org-p."""
    from ai.egress.doors.service import DoorsService

    engine = FakeEngine()
    caller = AccountInfo(userId='u0', organization={'id': 'org-p', 'name': 'org-p', 'permissions': [], 'teams': []})
    engine.admit('p0', _control(control_id='=control/p0', key='=control/p0', userId='u0', orgId='org-p'), caller)
    loop = asyncio.new_event_loop()
    ready, box = threading.Event(), {}

    def run_loop():
        asyncio.set_event_loop(loop)
        service = DoorsService(
            identity=FakeIdentity(),
            engine_of={'e1': engine}.get,
            account=FakeAccount(limits={}),
            resolver=resolver,
            backends=backends,
        )
        server = loop.run_until_complete(asyncio.start_server(service.serve, '127.0.0.1', 0))
        box.update(service=service, server=server, port=server.sockets[0].getsockname()[1])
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


def _measure(name: str, warm: Callable[[], Any], refuse: Callable[[], Dict[str, Any]], *, fetches: bool = True) -> None:
    """Warm, take the baseline, ask for the refusal; the pool and the traced bytes 0.5 s after, then after a collection."""
    from ai.egress.doors.memory import MEMORY

    was = gc.isenabled()
    gc.disable()
    tracemalloc.start()
    try:
        warmed = warm()
        assert warmed is None or warmed.get('success'), f'the warm-up call failed: {str(warmed)[:300]}'
        gc.collect()
        used0, traced0 = MEMORY.used, tracemalloc.get_traced_memory()[0]
        start = time.monotonic()
        reply = refuse()
        took = time.monotonic() - start
        time.sleep(0.5)
        used1, (traced1, peak) = MEMORY.used, tracemalloc.get_traced_memory()
        gc.collect()
        traced2 = tracemalloc.get_traced_memory()[0]
    finally:
        tracemalloc.stop()
        if was:
            gc.enable()
    error = (reply.get('body') or {}).get('error') or {}
    print(
        f'\n{name}: answered in {took:.1f}s, {"success" if reply.get("success") else "refused"} '
        f'[{error.get("class")}/{error.get("kind")}] {str(error.get("message"))[:140]!r}\n'
        f'  0.5 s after: pool +{(used1 - used0) / _MIB:.1f} MiB, traced python +{(traced1 - traced0) / _MIB:.1f} MiB '
        f'(peak +{(peak - traced0) / _MIB:.0f}); after gc.collect: traced +{(traced2 - traced0) / _MIB:.1f} MiB'
    )
    assert not reply.get('success'), f'{name}: not refused, so the case proves nothing: {str(reply)[:300]}'
    if fetches:
        assert peak - traced0 > 16 * _MIB, f'{name}: the refusal fetched almost nothing, so the case proves nothing'
    else:
        # Refused before any of it reached Python (at the wire): nothing was ever held to pin
        assert peak - traced0 <= _TRACED_SLACK, f'{name}: {(peak - traced0) / _MIB:.0f} MiB was held before the refusal'
    assert used1 - used0 <= _POOL_SLACK, f'{name}: {(used1 - used0) / _MIB:.0f} MiB still counted after the refusal'
    assert traced1 - traced0 <= _TRACED_SLACK, (
        f'{name}: {(traced1 - traced0) / _MIB:.0f} MiB of what was refused still held 0.5 s after it, uncharged '
        f'({(traced2 - traced0) / _MIB:.0f} MiB after a collection: pinned until the cycle collector runs)'
    )


# ==== Graph ===========================================================================================================


def test_a_graph_value_too_large_to_shape_pins_nothing_after_its_refusal():
    dsn = os.environ.get('RR_AUDIT_GRAPH_DSN_A')
    if not dsn:
        pytest.skip('Set RR_AUDIT_GRAPH_DSN_A')
    from ai.egress.doors.graph import GraphBackend
    from tests.ai.egress.doors.audit.test_charge_vs_held import _Graph

    with _rig(_Graph(dsn), {'graph': GraphBackend}) as rig:
        client = _Client(rig['port'], 'token-1')
        try:
            handle = client.ask('gw.open', {'instance': 'i1', 'correlationId': 'p0', 'door': 'graph'})['body']['handle']

            def query(cypher: str) -> Dict[str, Any]:
                args = {'correlationId': 'p0', 'handle': handle, 'cypher': cypher, 'graph': 'g_audit', 'timeout': 120}
                return client.ask('gw.graph.query', args)

            _measure(
                'graph, too large to shape',
                lambda: query('UNWIND range(1, 1000) AS i RETURN collect(i) AS c'),
                lambda: query('UNWIND range(1, 4000000) AS i RETURN collect(i) AS c'),
            )
        finally:
            client.close()


# ==== Database ========================================================================================================

#: Each a statement and what holds it back: past the result cap; one value past the party's cap; a pool wait.
_DATABASE = {
    'past the result cap': "SELECT g AS n, repeat('x', 1000000) AS v FROM pg_catalog.generate_series(1, 80) AS g",
    'oversize value': "SELECT repeat('x', 200000000) AS v",
    'pool wait timed out': "SELECT g AS n, repeat('x', 1000000) AS v FROM pg_catalog.generate_series(1, 60) AS g",
}


@pytest.mark.parametrize('case', sorted(_DATABASE))
def test_a_database_refusal_mid_fetch_pins_nothing_after_it(case):
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN')
    from ai.egress.doors.database import DatabaseBackend
    from ai.egress.doors.memory import MEMORY, Holder

    hold: Optional[Holder] = None
    with _rig(_OneDatabase(dsn), {'database': DatabaseBackend}) as rig:
        client = _Client(rig['port'], 'token-1')
        try:
            handle = client.ask('gw.open', {'instance': 'i1', 'correlationId': 'p0', 'door': 'database'})['body'][
                'handle'
            ]

            def read(sql: str) -> Dict[str, Any]:
                return client.ask('gw.db.read', {'correlationId': 'p0', 'handle': handle, 'sql': sql, 'timeout': 120})

            if case == 'pool wait timed out':
                # The org's cap held by another of its parties, all but 40 MiB (about 20 of its 60 rows), before the
                # baseline: the read waits for the rest, and its wait ends at the pool's bound (RR_DOORS_POOL_WAIT)
                if MEMORY.pool_wait > 1.0:
                    pytest.skip('run with RR_DOORS_POOL_WAIT=0.5 (read when the pool is built), in its own process')
                hold = Holder('org-p', person='other', owner='user/other')
                assert MEMORY.try_reserve(hold, min(MEMORY.cap, MEMORY.capacity) - 40 * _MIB)
            # One value past the party's cap cannot pass the 64 MiB result cap at the floor pool (cap 288 MiB): on
            # 0d173823f5 it is refused at the wire, before any of it reaches Python (11:31)
            _measure(
                f'database, {case}',
                lambda: read('SELECT 1 AS one'),
                lambda: read(_DATABASE[case]),
                fetches=case != 'oversize value',
            )
        finally:
            if hold is not None:
                MEMORY.release(hold)
            client.close()


# ==== Vector ==========================================================================================================


def test_vector_rows_past_the_cap_pin_nothing_after_their_refusal():
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN (a database with pgvector)')
    psycopg2 = pytest.importorskip('psycopg2')
    with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_catalog.pg_extension WHERE extname OPERATOR(pg_catalog.=) 'vector'")
        installed = cur.fetchone() is not None
    conn.close()
    if not installed:
        pytest.skip('pgvector is not installed in the RR_TEST_PG_DSN database')
    from ai.egress.doors.vector import MAX_DIMS, VectorBackend

    collection = 'audit_pin_vec'
    vec = base64.b64encode(struct.pack(f'<{MAX_DIMS}f', *[random.random() for _ in range(MAX_DIMS)])).decode()
    with _rig(_OneDatabase(dsn), {'vector': VectorBackend}) as rig:
        client = _Client(rig['port'], 'token-1')
        handle = client.ask('gw.open', {'instance': 'i1', 'correlationId': 'p0', 'door': 'vector'})['body']['handle']

        def vec_op(op: str, **args: Any) -> Dict[str, Any]:
            return client.ask(
                f'gw.vec.{op}', {'correlationId': 'p0', 'handle': handle, 'collection': collection, **args}
            )

        try:
            made = vec_op('ensure', dims=MAX_DIMS)
            assert made.get('success'), made
            for start in range(0, 600, 50):
                chunks = [
                    {'objectId': f'o{j}', 'chunkId': 0, 'content': 'c', 'embedding': vec}
                    for j in range(start, start + 50)
                ]
                put = vec_op('upsert', chunks=chunks)
                assert put.get('success'), str(put)[:300]
            _measure(
                'vector, rows past the cap',
                lambda: vec_op('get', limit=5, withEmbeddings=True),
                lambda: vec_op('get', limit=600, withEmbeddings=True),
            )
        finally:
            with contextlib.suppress(Exception):
                vec_op('drop')
            client.close()
