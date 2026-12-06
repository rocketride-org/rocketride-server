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
Doors audit, areas C and H: the vector door's reads of the widest rows a node can store, against the process peak.

A collection of MAX_DIMS (16,000) dimensions holds 600 chunks; ``get`` and
``search`` ask for all of them with their embeddings (about 96 MB as text,
past the 64 MiB result cap). The claim: refused at the cap, with the process
holding far less than the result. Measured on 4a7a0576b1 (2026-12-05 18:16):
refused, peak +28 MiB (get) and +42 MiB (search).

Live: ``RR_TEST_PG_DSN`` on a database with pgvector; run alone (``-k``) so the peak is this test's.
"""

from __future__ import annotations

import base64
import os
import random
import struct

import pytest

_BOUND = 160 * 1024 * 1024


def _peak() -> int:
    psutil = pytest.importorskip('psutil')
    info = psutil.Process().memory_info()
    return getattr(info, 'peak_wset', None) or info.rss


@pytest.mark.parametrize('op', ['get', 'search'])
def test_the_widest_rows_are_refused_at_the_cap_and_never_held(op):
    """600 chunks of 16,000-dimension embeddings read back with them: refused at the cap; the peak grows < 160 MiB."""
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN (a database with pgvector)')
    psycopg2 = pytest.importorskip('psycopg2')
    # The door never installs pgvector (an operator does): a database without it is not this test's
    with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_catalog.pg_extension WHERE extname OPERATOR(pg_catalog.=) 'vector'")
        installed = cur.fetchone() is not None
    conn.close()
    if not installed:
        pytest.skip('pgvector is not installed in the RR_TEST_PG_DSN database')
    from ai.egress.doors.targets import Target
    from ai.egress.doors.vector import MAX_DIMS, VectorBackend

    door = VectorBackend(
        Target(key=f'audit:vec:{op}', kind='org', owner_id='o', org_id='o', dialect='postgresql', url=dsn)
    )
    collection = f'audit_vec_{op}'
    vec = base64.b64encode(struct.pack(f'<{MAX_DIMS}f', *[random.random() for _ in range(MAX_DIMS)])).decode()
    try:
        door.call('ensure', {'collection': collection, 'dims': MAX_DIMS}, None)
        for start in range(0, 600, 50):
            chunks = [
                {'objectId': f'o{j}', 'chunkId': 0, 'content': 'c', 'embedding': vec} for j in range(start, start + 50)
            ]
            door.call('upsert', {'collection': collection, 'chunks': chunks}, None)
        args = {'collection': collection, 'limit': 600, 'withEmbeddings': True}
        if op == 'search':
            args['embedding'] = vec
        before = _peak()
        with pytest.raises(Exception, match='over the vector door cap'):
            door.call(op, args, None)
        grew = _peak() - before
    finally:
        try:
            door.call('drop', {'collection': collection}, None)
        finally:
            door.close()
    print(f'\n{op}: refused at the cap; peak grew {grew / 2**20:.0f} MiB')
    assert grew < _BOUND, f'{op} of rows past the cap grew the process {grew / 2**20:.0f} MiB'
