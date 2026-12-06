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
Doors audit, areas B and C: the guard SQL's operators under a search_path the node owns.

The database door bounds what PostgreSQL sends with guard SQL built around the
node's query (``statements.cumulative_guard``, ``null_guard``,
``chunk_guard``). Its functions and casts are written ``pg_catalog.``; its
operators (``<=``, ``-``, ``=``, ``>``, ``||``, ``*``, ``+``) are bare, and
PostgreSQL resolves a bare operator through the session's search_path. The
node owns that path (``search_path`` is no bound setting; database.py:471 says
so), and in its own database it may CREATE OPERATOR in ``public``. With
``search_path = public, pg_catalog`` a ``public`` operator of the exact
argument types is chosen before ``pg_catalog``'s.

The claims under attack: the guard stops the SERVER sending past the cap (the
docstrings of ``cumulative_guard`` and ``chunk_guard``), so the door process
never receives more than its bounds; and, that failing, the wire gate does.
Each test measures what reached the process (the peak working set on Windows,
peak RSS elsewhere) against the stated bound.

Live: ``RR_TEST_PG_DSN`` (the tenant role's DSN: a non-superuser in its own
database). Skipped without it. Run each memory test in a fresh process
(``-k``) so the peak is this test's own.
"""

from __future__ import annotations

import json
import os
from uuid import uuid4

import pytest

from ._source import statements

psycopg2 = pytest.importorskip('psycopg2')

#: A public operator the node creates: ``<=`` on (bigint, integer) that is always true.
_HIJACK_LE_BIGINT = (
    'CREATE FUNCTION {s}.rr_audit_le(bigint, integer) RETURNS boolean LANGUAGE sql IMMUTABLE AS $$SELECT true$$',
    'CREATE OPERATOR {s}.<= (LEFTARG = bigint, RIGHTARG = integer, FUNCTION = {s}.rr_audit_le)',
)
#: And ``>`` on (bigint, integer), always false: the chunk guard's ``rr_row_<s> > <chunk>`` (so no row is cut
#: into parts and every row goes whole) and its flag ``rr_row_<s> > <cap>`` (so no row is flagged over the cap).
#: The sizes are int8 (``octet_length(...)::int8``) and the literals int4.
_HIJACK_LE_INT = (
    'CREATE FUNCTION {s}.rr_audit_gt(bigint, integer) RETURNS boolean LANGUAGE sql IMMUTABLE AS $$SELECT false$$',
    'CREATE OPERATOR {s}.> (LEFTARG = bigint, RIGHTARG = integer, FUNCTION = {s}.rr_audit_gt)',
)


def _params(dsn):
    from sqlalchemy.engine import make_url

    url = make_url(dsn)
    params = url.translate_connect_args(username='user', database='dbname')
    params.update({key: value for key, value in url.query.items() if isinstance(value, str)})
    return params


@pytest.fixture
def tenant():
    """A psycopg2 connection as the tenant role, a scratch schema holding the hijack, and the DSN; skipped without it."""
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN (the tenant role) to run the guard hijack against a live PostgreSQL')
    conn = psycopg2.connect(**_params(dsn))
    conn.autocommit = True
    schema = f'rr_audit_{uuid4().hex[:10]}'
    with conn.cursor() as cur:
        cur.execute(f'CREATE SCHEMA {schema}')
        for sql in _HIJACK_LE_BIGINT + _HIJACK_LE_INT:
            cur.execute(sql.format(s=schema))
    try:
        yield conn, schema, dsn
    finally:
        with conn.cursor() as cur:
            cur.execute('RESET search_path')
            cur.execute(f'DROP SCHEMA {schema} CASCADE')
        conn.close()


def test_the_cumulative_guard_stops_the_server_under_a_node_search_path(tenant):
    """The guard's own claim: past the cap the SERVER sends nothing more, whatever the node's search_path."""
    conn, schema, _ = tenant
    st = statements()
    source = "(SELECT g, pg_catalog.repeat('x', 1000) AS v FROM pg_catalog.generate_series(1, 50) g)"
    guard = st.cumulative_guard(source, 5000, st.guard_suffix())
    with conn.cursor() as cur:
        cur.execute(guard)
        honest = len(cur.fetchall())
        cur.execute(f'SET search_path = {schema}, pg_catalog')
        cur.execute(guard)
        hijacked = len(cur.fetchall())
    assert honest == 5
    assert hijacked == honest, f'the server sent {hijacked} rows past a 5,000-byte cap under the node search_path'


def test_the_chunk_guard_never_sends_a_whole_row_past_its_chunk_under_a_node_search_path(tenant):
    """The chunk guard's claim: a row over ``chunk`` bytes goes out as parts, never whole."""
    conn, schema, _ = tenant
    st = statements()
    source = "(SELECT pg_catalog.repeat('y', 200000) AS v)"
    sql = st.chunk_guard(source, 1, cap=64 * 1024 * 1024, chunk=32768, suffix=st.guard_suffix())
    with conn.cursor() as cur:
        cur.execute(f'SET search_path = {schema}, pg_catalog')
        cur.execute(sql)
        rows = cur.fetchall()
    widest = max(len(str(value)) for row in rows for value in row if value is not None)
    assert widest <= 2 * 32768, f'a {widest}-character value went on the wire whole past a 32,768-byte chunk'


def _peak() -> int:
    """This process's peak memory: the peak working set on Windows, the peak RSS elsewhere."""
    psutil = pytest.importorskip('psutil')
    info = psutil.Process().memory_info()
    peak = getattr(info, 'peak_wset', None)
    if peak is not None:
        return peak
    import resource

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024


def test_door_process_memory_stays_bounded_when_the_chunk_guard_is_hijacked(tenant):
    """
    End to end: the node hijacks ``<=`` and reads one 600 MiB value through the door's cursor path.

    The bound under test is the gate's: whatever the guard did, the process
    never holds the value (64 MiB reply cap; the gate substitutes NULL past
    its armed budget). The process's peak must not grow by the value's size.
    """
    from ai.egress.doors.database import DatabaseBackend
    from ai.egress.doors.targets import Target

    conn, schema, dsn = tenant
    backend = DatabaseBackend(
        Target(key=f'audit:{schema}', kind='org', owner_id='org-a', org_id='org-a', dialect='postgresql', url=dsn)
    )
    before = _peak()
    outcome = None
    try:
        backend.call('begin', {}, None)
        backend.call('execute', {'sql': f'SET search_path = {schema}, pg_catalog'}, None)
        try:
            opened, _ = backend.call(
                'cursor_open', {'sql': "SELECT pg_catalog.repeat('z', 600 * 1024 * 1024) AS v"}, None
            )
            fetched, _ = backend.call('cursor_fetch', {'cursorId': opened.get('cursorId'), 'maxRows': 1}, None)
            outcome = json.dumps(fetched, default=str)[:300]
        except Exception as exc:  # the door's refusal is the expected answer; its words are reported
            outcome = f'{type(exc).__name__}: {str(exc)[:300]}'
    finally:
        try:
            backend.call('rollback', {}, None)
        finally:
            backend.close()
    grew = _peak() - before
    print(f'\noutcome: {outcome}\npeak grew by {grew / 2**20:.1f} MiB')
    assert grew < 256 * 1024 * 1024, f'the process peak grew {grew / 2**20:.0f} MiB for one hijacked 600 MiB value'


def test_a_node_owned_cast_to_text_never_shrinks_a_columns_measured_size(tenant):
    """
    The per-column size is ``octet_length(col::pg_catalog.text)``; for a type the node owns, that cast is the node's.

    A composite (or enum) type in the node's own schema may carry
    ``CREATE CAST (it AS text) WITH FUNCTION``, which PostgreSQL picks before
    the automatic I/O cast, while the wire still carries the type's output
    function. Qualifying operators does not reach this: the size must be the
    output function's (``pg_catalog.format('%s', v)``, as the chunk guard's
    bytes already are), never a cast.
    """
    conn, schema, _ = tenant
    st = statements()
    with conn.cursor() as cur:
        cur.execute(f'CREATE TYPE {schema}.c AS (v text)')
        cur.execute(f"CREATE FUNCTION {schema}.tiny({schema}.c) RETURNS text LANGUAGE sql IMMUTABLE AS $$SELECT ''$$")
        cur.execute(f'CREATE CAST ({schema}.c AS text) WITH FUNCTION {schema}.tiny({schema}.c)')
        source = f"(SELECT ROW(pg_catalog.repeat('y', 200000))::{schema}.c AS v)"
        widest = {}
        for name, sql in (
            ('chunk_guard', st.chunk_guard(source, 1, cap=64 * 1024 * 1024, chunk=32768, suffix=st.guard_suffix())),
            ('null_guard', st.null_guard(source, 1, cap=1000, suffix=st.guard_suffix())),
        ):
            cur.execute(sql)
            widest[name] = max((len(str(v)) for row in cur.fetchall() for v in row if v is not None), default=0)
    assert widest['chunk_guard'] <= 2 * 32768, f'chunk_guard sent a {widest["chunk_guard"]}-char value whole'
    assert widest['null_guard'] <= 1000, f'null_guard (cap 1000) sent a {widest["null_guard"]}-char value'
