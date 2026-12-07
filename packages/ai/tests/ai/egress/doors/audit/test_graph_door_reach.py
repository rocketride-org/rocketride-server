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
Doors audit, areas B, C and H (Status's review of 4a7a0576b1, G1 and G2): the graph door's reach and its decode.

G1: with ``readOnly: false`` the graph door takes the RAW plan, which skips the
firewall's function allow-list. These tests send the Postgres calls the
database door refuses and assert none runs (proven so on 4a7a0576b1: Cypher
passes every argument as agtype and has no casts), and that no schema-qualified
function runs on the RAW path at all (it does today: pg_backend_pid(),
txid_current(), random(), inet_server_port()).

G2: one large ``collect()`` value is decoded in pure Python before any bound.
The process's peak, the operation's deadline, and another tenant's reads are
measured at 1M and 4M elements (4a7a0576b1: +1,275 MiB / 49 s and +5,123 MiB /
268 s past a 120 s timeout, another tenant's worst read 2.1 s and 11.3 s).

Live: ``RR_AUDIT_GRAPH_DSN_A`` and ``RR_AUDIT_GRAPH_DSN_B`` (two tenants' AGE
databases on one server, NOSUPERUSER roles with the provisioner's grants, a
graph ``g_audit`` in each). Run each G2 case in its own process.
"""

from __future__ import annotations

import os
import threading
import time

import pytest

_REFUSED_CALLS = [
    "RETURN pg_catalog.query_to_xml('SELECT current_user', true, false, '')",
    "RETURN pg_catalog.set_config('statement_timeout', '0', false)",
    'RETURN pg_catalog.pg_advisory_lock(42)',
    'RETURN pg_catalog.pg_sleep(30)',
    'RETURN pg_catalog.pg_terminate_backend(1)',
    "RETURN pg_catalog.pg_read_file('postgresql.conf')",
]

_ANY_SCHEMA_QUALIFIED = [
    'RETURN pg_catalog.pg_backend_pid()',
    'RETURN pg_catalog.txid_current()',
    'RETURN pg_catalog.inet_server_port()',
    'RETURN pg_catalog.random()',
]


def _door(env):
    dsn = os.environ.get(env)
    if not dsn:
        pytest.skip(f'Set {env} (an AGE tenant database)')
    from ai.egress.doors.graph import GraphBackend
    from ai.egress.doors.targets import Target

    return GraphBackend(Target(key=f'audit:{env}', kind='org', owner_id=env, org_id=env, dialect='postgresql', url=dsn))


@pytest.mark.parametrize('read_only', [False, True])
@pytest.mark.parametrize('cypher', _REFUSED_CALLS)
def test_no_postgres_call_the_database_door_refuses_runs_through_the_graph_door(cypher, read_only):
    """Every such call is refused, on the RAW (write) path as on the SAFE (read) path."""
    door = _door('RR_AUDIT_GRAPH_DSN_A')
    try:
        with pytest.raises(Exception):
            door.call('query', {'cypher': cypher, 'graph': 'g_audit', 'readOnly': read_only}, None)
    finally:
        door.close()


@pytest.mark.parametrize('cypher', _ANY_SCHEMA_QUALIFIED)
def test_the_raw_path_runs_no_schema_qualified_function(cypher):
    """The write path refuses a schema-qualified call as the read path does (LOW on 4a7a0576b1: they run)."""
    door = _door('RR_AUDIT_GRAPH_DSN_A')
    try:
        with pytest.raises(Exception):
            door.call('query', {'cypher': cypher, 'graph': 'g_audit', 'readOnly': False}, None)
    finally:
        door.close()


def _peak() -> int:
    psutil = pytest.importorskip('psutil')
    info = psutil.Process().memory_info()
    return getattr(info, 'peak_wset', None) or info.rss


@pytest.mark.parametrize('count', [1_000_000, 4_000_000])
def test_one_large_collect_is_bounded_in_memory_and_time_and_never_stalls_another_tenant(count):
    """Peak under 512 MiB, the operation ends within its timeout + 10 s, another tenant's worst read under 2.5 s."""
    a, b = _door('RR_AUDIT_GRAPH_DSN_A'), _door('RR_AUDIT_GRAPH_DSN_B')
    b.call('query', {'cypher': 'RETURN 1', 'graph': 'g_audit'}, None)
    latencies, done = [], threading.Event()

    def reader():
        while not done.is_set():
            t = time.perf_counter()
            b.call('query', {'cypher': 'RETURN 1', 'graph': 'g_audit'}, None)
            latencies.append(time.perf_counter() - t)

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    time.sleep(0.5)
    before = _peak()
    timeout = 120
    t = time.perf_counter()
    try:
        a.call(
            'query',
            {'cypher': f'UNWIND range(1, {count}) AS i RETURN collect(i) AS c', 'graph': 'g_audit', 'timeout': timeout},
            None,
        )
        outcome = 'answered'
    except Exception as exc:  # a refusal is fine; the cost of reaching it is what is measured
        outcome = f'{type(exc).__name__}: {str(exc)[:100]}'
    took = time.perf_counter() - t
    time.sleep(0.5)
    done.set()
    thread.join(60)
    grew = _peak() - before
    a.close()
    b.close()
    worst = max(latencies, default=0)
    print(
        f'\ncollect({count}): {took:.1f}s -> {outcome}; peak +{grew / 2**20:.0f} MiB; other tenant worst {worst:.2f}s'
    )
    # Status's D2: a plain value goes through json and is bounded only by the 64 MiB result cap, so it is ANSWERED.
    # Since 327j (0d173823f5, Status's (d)) a value whose shaping bound passes the party's cap is refused in memory
    # words before it is decoded ("read in parts"); F56 (shaping agtype without the full parse) removes that refusal.
    # Until then either outcome passes, provided the refusal is that one and the bounds below hold (7779010743: 4M
    # refused in 3.5 s, peak +102 MiB, the other tenant's worst 0.12 s)
    shaped_refusal = outcome.startswith('DoorMemoryFailure') and 'too large for the server to hold' in outcome
    assert outcome == 'answered' or shaped_refusal, f'collect({count}) of plain values was not answered: {outcome}'
    assert grew < 512 * 2**20, f'one collect() of {count} grew the server process {grew / 2**20:.0f} MiB'
    assert took < timeout + 10, f'the operation ran {took:.0f}s against its {timeout}s timeout'
    assert worst < 2.5, f"another tenant's read waited {worst:.1f}s"


def test_an_annotated_value_over_one_mib_is_refused_in_words_before_it_is_parsed():
    """
    Status's D2: one agtype value carrying graph entities (::vertex / ::edge) is bounded at 1 MiB of text before the
    parse. A collect() of 20,000 vertices with a 100-character property each is ~3 MiB: refused, in words, quickly,
    with the process peak small.
    """
    a = _door('RR_AUDIT_GRAPH_DSN_A')
    try:
        a.call(
            'query',
            {
                'cypher': "UNWIND range(1, 20000) AS i CREATE (:AuditBig {i: i, pad: '" + 'p' * 100 + "'})",
                'graph': 'g_audit',
                'readOnly': False,
                'timeout': 120,
            },
            None,
        )
        before = _peak()
        t = time.perf_counter()
        with pytest.raises(Exception) as refused:
            a.call(
                'query',
                {'cypher': 'MATCH (n:AuditBig) RETURN collect(n) AS c', 'graph': 'g_audit', 'timeout': 120},
                None,
            )
        took = time.perf_counter() - t
        grew = _peak() - before
        words = str(refused.value)
        print(f'\nannotated collect: refused in {took:.1f}s: {words[:160]}; peak +{grew / 2**20:.0f} MiB')
        assert '1 MiB' in words or 'MiB' in words, f'the refusal does not name the bound: {words}'
        assert took < 10 and grew < 128 * 2**20, f'refused only after {took:.1f}s and +{grew / 2**20:.0f} MiB'
    finally:
        try:
            a.call(
                'query',
                {'cypher': 'MATCH (n:AuditBig) DELETE n', 'graph': 'g_audit', 'readOnly': False, 'timeout': 120},
                None,
            )
        finally:
            a.close()
