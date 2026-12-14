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
The byte pool's hard caps per org, person and pipeline owner hold against real reads.

A reservation is granted only while the pool, the binding's ORG, its PERSON
and the pipeline's OWNER each stay within their cap (capacity x
RR_DOORS_ORG_SHARE); every pool wait ends at 10 s; nothing is reclaimed.
These tests drive real DatabaseBackends on a live PostgreSQL in parallel and
sample the pool (``memory.MEMORY``) throughout:

- one org's eight concurrent 60 MB reads hold at most the org's cap, and
  another org's read is served while they run;
- four orgs calling one pipeline owner hold at most the owner's cap;
- one person acting in three orgs holds at most the person's cap, and
  another person is served;
- after each, the pool is back to zero.

Run in its own process with the pool at its floor so the caps bind:
``RR_DOORS_MEMORY_BYTES=1`` (1,536 MiB; caps 384 MiB). Live: ``RR_TEST_PG_DSN``.
"""

from __future__ import annotations

import os
import threading
import time
from typing import List, Tuple

import pytest

_BIG = "SELECT pg_catalog.repeat('r', 60000000) AS v"


def _dsn():
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN')
    return dsn


def _backend(dsn, org, person, owner, key):
    from ai.egress.doors.backend import Target
    from ai.egress.doors.database import DatabaseBackend

    return DatabaseBackend(
        Target(key=key, kind='org', owner_id=org, org_id=org, dialect='postgresql', url=dsn, person=person, owner=owner)
    )


def _run(parties: List[Tuple[str, str, str]], probe: Tuple[str, str, str], sample):
    """Every party reads _BIG at once; ``probe`` reads it once in the middle; ``sample()`` runs throughout."""
    from ai.egress.doors.memory import MEMORY

    dsn = _dsn()
    seen, queued, done = [], [], threading.Event()
    outcomes: List[str] = [''] * len(parties)

    def sampler():
        while not done.is_set():
            seen.append(sample(MEMORY))
            queued.append(MEMORY.waiting())
            time.sleep(0.01)

    def reader(i, org, person, owner):
        door = _backend(dsn, org, person, owner, f'audit:cap:{i}')
        try:
            door.call('read', {'sql': _BIG}, None)
            outcomes[i] = 'ok'
        except Exception as exc:
            outcomes[i] = f'{getattr(exc, "kind", type(exc).__name__)}'
        finally:
            door.close()

    s = threading.Thread(target=sampler, daemon=True)
    s.start()
    threads = [threading.Thread(target=reader, args=(i, *p)) for i, p in enumerate(parties)]
    for t in threads:
        t.start()
    time.sleep(1.0)
    probe_door = _backend(dsn, *probe, 'audit:cap:probe')
    t0 = time.perf_counter()
    try:
        probe_door.call('read', {'sql': _BIG}, None)
        probe_out = 'ok'
    except Exception as exc:
        probe_out = f'{getattr(exc, "kind", type(exc).__name__)}: {str(exc)[:80]}'
    probe_time = time.perf_counter() - t0
    probe_door.close()
    for t in threads:
        t.join(300)
    time.sleep(0.5)
    done.set()
    s.join(10)
    return MEMORY, seen, outcomes, probe_out, probe_time, max(queued, default=0)


def _cap(memory) -> int:
    cap = memory.cap
    return cap() if callable(cap) else cap


#: How long the other party's read may take before the test calls it hung. Not a speed bound: the reads run beside
#: the capped party's, so their time follows the machine's load, and a busy machine took 15 to 18 seconds.
CONST_PROBE_HANG_SECONDS = 120


def _assert_served_while_capped(
    outcomes: List[str], queued: int, probe_out: str, probe_time: float, other: str
) -> None:
    """
    The capped party was held at its cap during the run, and the other party was served all the same.

    That the cap took effect shows as the capped party's reads held back: queued in the pool behind it (on an
    idle machine every read waits its turn and is served) or refused as busy (on a loaded one some give up).
    That the other party was not starved by it shows in its own read, answered ok. Time plays no part in
    either, except that the other party's read must not hang.
    """
    refused = sum(1 for outcome in outcomes if outcome == 'busy')
    assert queued > 0 or refused > 0, (
        f'the cap never held back a read of the capped party: none queued, outcomes {outcomes}'
    )
    assert probe_out == 'ok', f'another {other} was not served while the cap held: {probe_out}'
    assert probe_time < CONST_PROBE_HANG_SECONDS, f"another {other}'s read hung: {probe_time:.1f}s"


# Counts the process's byte pool or the database's backends: one worker at a time under --dist loadgroup
@pytest.mark.xdist_group('doors-live-shared')
def test_one_org_holds_at_most_its_cap_and_another_org_is_served():
    """Eight concurrent reads of one org: it never holds past its cap; another org is served; the pool ends at 0."""
    memory, seen, outcomes, probe_out, probe_time, queued = _run(
        [('org-a', f'user/a{i}', f'user/a{i}') for i in range(8)],
        ('org-b', 'user/b', 'user/b'),
        lambda m: m.held('org-a'),
    )
    cap = _cap(memory)
    worst = max(seen, default=0)
    print(
        f'\norg cap{cap / 2**20:.0f} MiB; org-a held at most {worst / 2**20:.0f} MiB; outcomes {outcomes}; org-b {probe_out} in {probe_time:.1f}s; pool now {_used(memory) / 2**20:.1f} MiB'
    )
    assert worst <= cap, f'org-a held {worst / 2**20:.0f} MiB past its {cap / 2**20:.0f} MiB cap'
    _assert_served_while_capped(outcomes, queued, probe_out, probe_time, 'org')
    assert _used(memory) == 0, f'the pool did not return to zero: {_used(memory)} bytes'


# Counts the process's byte pool or the database's backends: one worker at a time under --dist loadgroup
@pytest.mark.xdist_group('doors-live-shared')
def test_h3_four_orgs_calling_one_owner_hold_at_most_the_owners_cap():
    """Four orgs' callers of one pipeline owner: the owner's holding never passes its cap; the pool ends at zero."""
    memory, seen, outcomes, probe_out, probe_time, queued = _run(
        [(f'org-{i}', f'user/c{i}', 'team/publisher') for i in range(4) for _ in range(2)],
        ('org-z', 'user/z', 'user/z'),
        lambda m: m.held(owner='team/publisher'),
    )
    cap = _cap(memory)
    worst = max(seen, default=0)
    print(
        f'\nowner cap{cap / 2**20:.0f} MiB; owner held at most {worst / 2**20:.0f} MiB; outcomes {outcomes}; other {probe_out} in {probe_time:.1f}s'
    )
    assert worst <= cap, f'one pipeline owner held {worst / 2**20:.0f} MiB past its {cap / 2**20:.0f} MiB cap'
    assert _used(memory) == 0


# Counts the process's byte pool or the database's backends: one worker at a time under --dist loadgroup
@pytest.mark.xdist_group('doors-live-shared')
def test_h4_one_person_in_three_orgs_holds_at_most_the_persons_cap_and_another_person_is_served():
    """One person acting in three orgs: their holding never passes the person cap; another person is served."""
    memory, seen, outcomes, probe_out, probe_time, queued = _run(
        [(f'org-p{i}', 'user/multi', f'user/multi-{i}') for i in range(3) for _ in range(3)],
        ('org-q', 'user/q', 'user/q'),
        lambda m: m.held(person='user/multi'),
    )
    cap = _cap(memory)
    worst = max(seen, default=0)
    print(
        f'\nperson cap{cap / 2**20:.0f} MiB; person held at most {worst / 2**20:.0f} MiB; outcomes {outcomes}; other {probe_out} in {probe_time:.1f}s'
    )
    assert worst <= cap, f'one person held {worst / 2**20:.0f} MiB past their {cap / 2**20:.0f} MiB cap'
    _assert_served_while_capped(outcomes, queued, probe_out, probe_time, 'person')
    assert _used(memory) == 0


def _used(memory) -> int:
    used = memory.used
    return used() if callable(used) else used
