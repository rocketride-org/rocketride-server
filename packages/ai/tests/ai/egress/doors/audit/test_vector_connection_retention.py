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
A vector door connection that received a large row keeps nothing the byte pool does not count.

libpq's input buffer grows to the largest single message and never shrinks while the connection lives. The door
closes a connection that received a row over 1 MiB at the operation's end, and inside a vector transaction (where the
connection must stay) charges its retained buffer to the pool until commit or rollback. Through the real listener,
one ~24 MB chunk (a buffer of 32 MiB):

A. outside a transaction, a get returning it: private bytes back within the slack with the handle still open;
B. inside begin ... commit: the pool counts at least the retained buffer until the commit, and exactly what it did
   before once committed; private bytes back within the slack after the commit;
C. a get of three of them, refused past the 64 MiB cap: private bytes back within the slack with the handle open.

Live: ``RR_TEST_PG_DSN`` on a database with pgvector; one case per process (``-k``), since it reads the process's
private bytes.
"""

from __future__ import annotations

import base64
import gc
import struct
import time
from typing import Any, Dict, Optional

import pytest

from tests.ai.egress.doors.audit.test_memory_error_in_listener import _Client, _OneDatabase
from tests.ai.egress.doors.audit.test_refusal_pins_nothing import _rig

#: Each case reads the whole process's private bytes, so it runs in a process of its own (the slow-test step,
#: or ``-k`` one case at a time), never inside a suite run where other tests' memory would move it.
pytestmark = pytest.mark.slow

_MIB = 1024 * 1024

#: One chunk's content: ~24 MB, a single row of that size on the wire (libpq's buffer then 32 MiB).
_CONTENT = 24 * 1000 * 1000

#: What may stay in private bytes after the connection lets go: noise, never the buffer.
_SLACK = 12 * _MIB

#: A 4-dimension embedding, as the door takes it: base64 of little-endian float32.
_VEC = base64.b64encode(struct.pack('<4f', 0.1, 0.2, 0.3, 0.4)).decode('ascii')


def _private() -> int:
    """
    What this process alone holds: Windows' private bytes, or elsewhere its unique set (USS).

    The virtual size it read before on POSIX never comes back down: glibc keeps freed blocks in its arenas, so a
    buffer let go read as kept. On glibc the free arenas are first given back (malloc_trim), so what is left is held.
    """
    psutil = pytest.importorskip('psutil')
    process = psutil.Process()
    private = getattr(process.memory_info(), 'private', 0)
    if private:
        return private
    try:
        import ctypes

        ctypes.CDLL('libc.so.6').malloc_trim(0)
    except (OSError, AttributeError):
        pass  # not glibc (macOS): its allocator gives large blocks back itself
    return process.memory_full_info().uss


def _settled() -> int:
    gc.collect()
    time.sleep(0.5)
    return _private()


def _pool(expected: Optional[int] = None) -> int:
    """
    The byte pool's count once the listener has given back the frame charges of the requests already answered.

    The listener gives a request's frame charge back just after the reply is written, on its own loop, so a pool read
    on the client's thread can land before it. This waits, at most 2 s and polling every 10 ms, until the count equals
    ``expected`` when the caller knows it, else until it has not changed for 50 ms; the caller's comparison stays exact.
    """
    from ai.egress.doors.memory import MEMORY

    deadline = time.monotonic() + 2.0
    last, still = MEMORY.used, 0
    while time.monotonic() < deadline:
        if expected is not None and last == expected:
            break
        time.sleep(0.01)
        now = MEMORY.used
        still = still + 1 if now == last else 0
        last = now
        if expected is None and still >= 5:
            break
    return last


def _retained(largest: int) -> int:
    """The buffer libpq keeps for a message of ``largest`` bytes: ``backend.retained_buffer``, else the same rule."""
    try:
        from ai.egress.doors.backend import retained_buffer

        return retained_buffer(largest)
    except ImportError:
        size = 16 * 1024
        while size < largest:
            size *= 2
        return size


@pytest.fixture
def vector_door():
    """A listener with the vector door, a handle on binding p0, a collection holding three ~24 MB chunks."""
    import os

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
    from ai.egress.doors.vector import VectorBackend

    with _rig(_OneDatabase(dsn), {'vector': VectorBackend}) as rig:
        client = _Client(rig['port'], 'token-1')
        handle = client.ask('gw.open', {'instance': 'i1', 'correlationId': 'p0', 'door': 'vector'})['body']['handle']

        def op(name: str, **args: Any) -> Dict[str, Any]:
            return client.ask(
                f'gw.vec.{name}', {'correlationId': 'p0', 'handle': handle, 'collection': 'audit_keep_vec', **args}
            )

        try:
            made = op('ensure', dims=4)
            assert made.get('success'), made
            for j in range(3):
                put = op(
                    'upsert',
                    chunks=[{'objectId': f'o{j}', 'chunkId': 0, 'content': 'x' * _CONTENT, 'embedding': _VEC}],
                )
                assert put.get('success'), str(put)[:300]
            # Connected, with only small messages so far
            assert op('get', limit=1, filter={'objectIds': ['none']})['success']
            yield op
        finally:
            try:
                op('drop')
            finally:
                client.close()


def test_a_large_vector_row_read_outside_a_transaction_leaves_the_connection_holding_nothing(vector_door):
    op = vector_door
    before = _settled()
    got = op('get', limit=1, filter={'objectIds': ['o0']})
    size = len(str((got.get('body') or {}).get('rows') or ''))
    del got
    after = _settled()
    print(
        f'\nA, outside a transaction: one ~{_CONTENT // 10**6} MB row read (reply {size / _MIB:.0f} MiB); private '
        f'+{(after - before) / _MIB:.1f} MiB with the handle open (libpq would keep {_retained(_CONTENT) / _MIB:.0f})'
    )
    assert size > _CONTENT, 'the row was not read, so the case proves nothing'
    assert after - before <= _SLACK, f'{(after - before) / _MIB:.0f} MiB kept by the open handle after a large row'


def test_a_large_vector_row_inside_a_transaction_is_counted_until_commit_and_let_go_after(vector_door):
    op = vector_door
    before_pool, before = _pool(), _settled()
    assert op('begin').get('success')
    got = op('get', limit=1, filter={'objectIds': ['o0']})
    assert got.get('success'), str(got)[:300]
    del got
    during_pool, during = _pool(), _settled()
    committed = op('commit')
    after_pool, after = _pool(before_pool), _settled()
    need = _retained(_CONTENT)
    print(
        f'\nB, inside begin...commit: pool +{(during_pool - before_pool) / _MIB:.0f} MiB before the commit (the buffer '
        f'is {need / _MIB:.0f}), +{(after_pool - before_pool) / _MIB:.0f} after; '
        f'private +{(during - before) / _MIB:.0f} before the commit, +{(after - before) / _MIB:.1f} after; '
        f'commit {committed.get("success")}'
    )
    assert committed.get('success'), committed
    assert during_pool - before_pool >= need, (
        f'the pool counted {(during_pool - before_pool) / _MIB:.0f} MiB for a connection keeping {need / _MIB:.0f}'
    )
    assert after_pool == before_pool, f'the pool is {(after_pool - before_pool) / _MIB:.0f} MiB off after the commit'
    assert after - before <= _SLACK, f'{(after - before) / _MIB:.0f} MiB still kept after the commit'


def test_a_refused_large_vector_read_leaves_the_connection_holding_nothing(vector_door):
    op = vector_door
    before = _settled()
    refused = op('get', limit=3, filter={'objectIds': ['o0', 'o1', 'o2']})
    error = ((refused.get('body') or {}).get('error') or {}) if not refused.get('success') else {}
    del refused
    after = _settled()
    print(
        f'\nC, three rows past the cap: refused [{error.get("class")}/{error.get("kind")}] '
        f'{str(error.get("message"))[:100]!r}; private +{(after - before) / _MIB:.1f} MiB with the handle open'
    )
    assert error, 'the read past the cap was answered, so the case proves nothing'
    assert after - before <= _SLACK, f'{(after - before) / _MIB:.0f} MiB kept by the open handle after a refusal'
