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
Many orgs' cursor pages through the real listener stay within the pool, and one owner within its cap.

The in-process test (test_memory_shapes.py::test_concurrent_cursor_pages_of_many_orgs_stay_within_the_pool)
holds each page in its test thread. Here every page goes the real way: a real ``DoorsService.serve`` listener,
real frames over a socket, real DatabaseBackends on PostgreSQL, so each page's charge is released when its frame
is written. Each binding is a caller in a process of its own (as task engines are) that opens a cursor over four
~50 MB rows of one shape and fetches
them one row a page, following any ``gw.page`` continuation. Floor pool: run with ``RR_DOORS_MEMORY_BYTES=1``;
default pool (2 GiB): leave it unset. Refusals are printed in full, with the pool's own charge (sampled) beside
the process's real growth.

Two cases:

- twelve orgs, twelve owners: all twelve served, the process peak grows by less than the pool plus
  256 MiB;
- one owner's pipeline in twelve orgs, beside three other owners (the owner cap): that owner never holds
  more than its cap, any of its callers not served is refused in words that it is the memory limit, the three
  other owners are all served meanwhile, and the process stays within the pool plus 256 MiB.

Run each case and shape in its own process (the peak is the process's), 3 times (3 of 3).

Live: ``RR_TEST_PG_DSN``. ``RR_AUDIT_CURSOR_TIMEOUT`` (seconds) is sent as each cursor's timeout (the door's
default when unset).
"""

from __future__ import annotations

import asyncio
import os
import json
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import pytest

from ai.account.models import AccountInfo
from ai.egress.doors.targets import Target, TargetResolver
from ai.egress.identity import EngineRef, IdentityError
from tests.ai.egress.doors.test_service import FakeAccount, FakeEngine, _control

#: Four rows of about 50 MB each, by shape.
_SHAPES = {
    'text': "SELECT pg_catalog.repeat('k', 50000000) AS v FROM pg_catalog.generate_series(1, 4)",
    'bytea': "SELECT pg_catalog.convert_to(pg_catalog.repeat('k', 25000000), 'UTF8') AS v FROM pg_catalog.generate_series(1, 4)",
    'json': "SELECT pg_catalog.to_json(pg_catalog.repeat('k', 50000000)) AS v FROM pg_catalog.generate_series(1, 4)",
}

#: A memory refusal on a head without its own error class: the words every cap shared then.
_MEMORY_WORDS = 'short of memory'

#: A memory refusal's own error class, and the words that name the owner's cap, on a head that has them.
_MEMORY_CLASS = 'memory'
_OWNER_CAP_WORDS = "pipeline's share"

_SERVED = '4 rows'


class _EngineByToken:
    """Engines by token (``token-<engine>``), as TaskIdentity proves them; any other token is refused."""

    async def engine_for(self, token: Optional[str], peer: Optional[str]) -> EngineRef:
        if not token or not token.startswith('token-e'):
            raise IdentityError(401, 'unknown_engine', 'The request does not come from an engine of this server')
        return EngineRef(token[len('token-') :])


class _OneDatabase(TargetResolver):
    """Every org reaches the one test database (the orgs are what the pool counts)."""

    def __init__(self, dsn: str) -> None:
        super().__init__(environ={}, root=lambda: '.')
        self._dsn = dsn

    async def target_for(self, account: Any, scope: Any, *, create: bool = True) -> Target:
        org = scope.org_id
        return Target(key=f'audit:{org}', kind='org', owner_id=org, org_id=org, dialect='postgresql', url=self._dsn)


#: One caller, run in a process of its own: argv port, token, correlation id, SQL, the parent's sys.path (JSON).
#: Prints a line holding _READY once its handle is open, waits for "go" on stdin, then reads its cursor a row a
#: page, following any gw.page continuation, and prints _RESULT + one JSON object: {"outcome": "4 rows" or the
#: refusal in full, "class": ...}. The markers, not whole lines: the engine prints its own start-up words (with
#: no newline when twelve start at once and wait for its installation lock) on the same stdout.
_READY = '@@audit-ready@@'
_RESULT = '@@audit-result@@'

#: Each cursor's timeout, sent at its open; '' leaves the door's default (30 s).
_CURSOR_TIMEOUT = os.environ.get('RR_AUDIT_CURSOR_TIMEOUT', '')
_CLIENT = r"""
import faulthandler, json, socket, sys
faulthandler.dump_traceback_later(900, exit=True)
sys.path[:0] = [p for p in json.loads(sys.argv[5]) if p not in sys.path]
from ai.egress.doors import decode_message, encode_message, frame_length

port, token, cid, sql = int(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
open_args = {'timeout': float(sys.argv[6])} if sys.argv[6] else {}
sock = socket.create_connection(('127.0.0.1', port), timeout=600)
seq = 0

def recv(n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(min(n - len(buf), 1 << 20))
        if not chunk:
            raise ConnectionError('the listener closed the connection')
        buf += chunk
    return bytes(buf)

def ask(command, arguments):
    global seq
    seq += 1
    sock.sendall(encode_message({'seq': seq, 'command': command, 'arguments': arguments}))
    return decode_message(recv(frame_length(recv(4))))[0]

def refusal(reply):
    body = reply.get('body')
    error = body.get('error') if isinstance(body, dict) else None
    words = f'message={reply.get("message")!r} body={body!r}'
    return words, (error.get('class') if isinstance(error, dict) else None)

def done(outcome, cls=None):
    print('\n@@audit-result@@' + json.dumps({'outcome': outcome, 'class': cls}), flush=True)
    sock.close()
    sys.exit(0)

assert ask('gw.hello', {'token': token})['success']
handle = ask('gw.open', {'instance': 'i1', 'correlationId': cid, 'door': 'database'})['body']['handle']
print('\n@@audit-ready@@', flush=True)
sys.stdin.readline()
try:
    opened = ask('gw.db.cursor_open', {'correlationId': cid, 'handle': handle, 'sql': sql, **open_args})
    if not opened.get('success'):
        words, cls = refusal(opened)
        done(f'open: {words}', cls)
    cursor = opened['body']['cursorId']
    rows = 0
    for _ in range(4):
        reply = ask('gw.db.cursor_fetch', {'correlationId': cid, 'handle': handle, 'cursorId': cursor, 'maxRows': 1})
        if not reply.get('success'):
            words, cls = refusal(reply)
            done(f'{rows} rows, then {words}', cls)
        rows += len(reply['body'].get('rows') or [])
        page = reply['body'].get('cursor')
        while page:
            more = ask('gw.page', {'correlationId': cid, 'handle': handle, 'cursor': page})
            if not more.get('success'):
                words, cls = refusal(more)
                done(f'{rows} rows, then page: {words}', cls)
            rows += len(more['body'].get('rows') or [])
            page = more['body'].get('cursor')
    done(f'{rows} rows')
except Exception as exc:
    done(f'{type(exc).__name__}: {exc}')
"""


def _peak() -> int:
    """The process's peak resident bytes: Windows' peak working set, Linux's VmHWM (else the current RSS)."""
    try:
        with open('/proc/self/status', encoding='ascii') as status:
            for line in status:
                if line.startswith('VmHWM:'):
                    return int(line.split()[1]) * 1024
    except OSError:
        pass
    psutil = pytest.importorskip('psutil')
    info = psutil.Process().memory_info()
    return getattr(info, 'peak_wset', None) or info.rss


@dataclass
class _Run:
    """One run's measures."""

    pool: int
    cap: int
    outcomes: List[str]
    grew: int
    charged: int
    owners: Dict[str, int] = field(default_factory=dict)
    classes: List[Optional[str]] = field(default_factory=list)
    waiters: int = 0
    took: float = 0.0

    def served(self, indexes) -> int:
        return sum(1 for i in indexes if self.outcomes[i] == _SERVED)


def _run(shape: str, bindings: List[Tuple[str, str]]) -> _Run:
    """
    Every binding (org, owner) opens a cursor of ``shape`` through one real listener at once and reads it a row a page.

    The pool's charge, each owner's held and the waiters are sampled every 5 ms beside the process's peak.
    """
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN')
    from ai.egress.doors.database import DatabaseBackend
    from ai.egress.doors.memory import MEMORY
    from ai.egress.doors.service import MAX_CONNECTIONS_PER_ENGINE, DoorsService

    n = len(bindings)
    # Each caller holds a connection of its own, and the listener keeps at most MAX_CONNECTIONS_PER_ENGINE per engine
    # (a further one closes the engine's oldest): the callers are spread over as many engines as that takes
    engines = {f'e{k + 1}': FakeEngine() for k in range(-(-n // MAX_CONNECTIONS_PER_ENGINE))}
    callers = []
    for i, (org, owner) in enumerate(bindings):
        caller = AccountInfo(userId=f'u{i}', organization={'id': org, 'name': org, 'permissions': [], 'teams': []})
        engine = f'e{i % len(engines) + 1}'
        control = _control(
            control_id=f'=control/c{i}',
            key=f'=control/c{i}',
            userId=owner,
            orgId=org,
            caller_id=f'u{i}',
            teamId=f'team-{i}',
            env_team=f'team-{i}',
        )
        engines[engine].admit(f'b{i}', control, caller)
        callers.append((engine, f'b{i}'))

    loop = asyncio.new_event_loop()
    ready, port_box = threading.Event(), []
    service: Optional[DoorsService] = None

    def run_loop():
        nonlocal service
        asyncio.set_event_loop(loop)
        service = DoorsService(
            identity=_EngineByToken(),
            engine_of=engines.get,
            account=FakeAccount(limits={}),
            resolver=_OneDatabase(dsn),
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

    outcomes = [''] * n
    classes: List[Optional[str]] = [None] * n

    owners = {f'user/{owner}' for _, owner in bindings}
    peaks = {o: 0 for o in owners}
    charged, waiters, sampling = [0], [0], threading.Event()

    def sample():
        while not sampling.is_set():
            charged[0] = max(charged[0], MEMORY.used)
            waiters[0] = max(waiters[0], MEMORY.waiting())
            for o in owners:
                peaks[o] = max(peaks[o], MEMORY.held(owner=o))
            time.sleep(0.005)

    # Each caller in a process of its own, as task engines are: its frames' decoding and buffers are not the door's
    path = json.dumps(sys.path)
    children = []
    for engine, cid in callers:
        token = f'token-{engine}'
        children.append(
            subprocess.Popen(
                [sys.executable, '-c', _CLIENT, str(port), token, cid, _SHAPES[shape], path, _CURSOR_TIMEOUT],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
        )
    # Every child's output drained as it comes (a child whose pipe fills blocks, and the engine's start-up lock
    # makes the others wait on it), its ready marker signalled
    said: List[List[str]] = [[] for _ in children]
    opened = [threading.Event() for _ in children]

    def drain(i: int) -> None:
        for line in children[i].stdout:
            said[i].append(line)
            if _READY in line:
                opened[i].set()

    drains = [threading.Thread(target=drain, args=(i,), daemon=True) for i in range(n)]
    for d in drains:
        d.start()
    for i in range(n):  # every handle open before any cursor (the barrier)
        assert opened[i].wait(300), f'caller {i} did not open its handle: {"".join(said[i])[-2000:]}'
    sampler = threading.Thread(target=sample, daemon=True)
    before = _peak()
    sampler.start()
    t0 = time.perf_counter()
    for child in children:
        child.stdin.write('go\n')
        child.stdin.flush()
    for i, child in enumerate(children):
        child.wait(900)
        drains[i].join(30)
        out = ''.join(said[i])
        found = [line for line in out.splitlines() if line.startswith(_RESULT)]
        if found:
            result = json.loads(found[-1][len(_RESULT) :])
            outcomes[i], classes[i] = result['outcome'], result['class']
        else:
            outcomes[i] = f'the caller ended without a result: {out[-2000:]}'
    took = time.perf_counter() - t0
    grew = _peak() - before
    sampling.set()
    sampler.join(5)
    # Every handle closed, rolling back, before the loop stops: its database backends end with the test, not with the
    # process, so a later test in the same process does not count them
    asyncio.run_coroutine_threadsafe(service.aclose(), loop).result(60)
    loop.call_soon_threadsafe(loop.stop)
    thread.join(30)
    return _Run(
        pool=MEMORY.capacity,
        cap=MEMORY.cap,
        outcomes=outcomes,
        classes=classes,
        grew=grew,
        charged=charged[0],
        owners=peaks,
        waiters=waiters[0],
        took=took,
    )


def _mib(n: int) -> str:
    return f'{n / 2**20:.0f} MiB'


@pytest.mark.slow
@pytest.mark.parametrize('shape', sorted(_SHAPES))
def test_twelve_orgs_of_twelve_owners_through_the_listener_are_all_served_within_the_pool(shape):
    """All twelve get their 4 rows; the process grows by less than the pool + 256 MiB."""
    run = _run(shape, [(f'org-{i}', f'owner-{i}') for i in range(12)])
    served = run.served(range(12))
    print(
        f'\n{shape}: pool {_mib(run.pool)}; pool charge peaked {_mib(run.charged)} with up to {run.waiters} waiting; '
        f'peak grew {_mib(run.grew)}; served {served}/12 in {run.took:.0f}s; {run.outcomes}'
    )
    assert served == 12, f'{12 - served} of 12 orgs were not served: {run.outcomes}'
    assert run.grew < run.pool + 256 * 2**20, f'the process grew {_mib(run.grew)} past a {_mib(run.pool)} pool + 256'


@pytest.mark.slow
@pytest.mark.parametrize('shape', sorted(_SHAPES))
def test_one_owners_twelve_orgs_hold_no_more_than_its_cap_while_other_owners_are_served(shape):
    """
    The owner cap: one pipeline's owner in twelve orgs, beside three other owners.

    The owner never holds more than its cap; any of its callers not served is refused in words that it is the
    memory limit; the three other owners are all served meanwhile; the process stays within the pool + 256 MiB.
    """
    shared = [(f'org-{i}', 'alice') for i in range(12)]
    others = [(f'org-x{i}', f'other-{i}') for i in range(3)]
    run = _run(shape, shared + others)
    mine, theirs = range(12), range(12, 15)
    alice = run.owners['user/alice']
    print(
        f'\n{shape}: pool {_mib(run.pool)}, cap {_mib(run.cap)}; alice held at most {_mib(alice)}; '
        f'pool charge peaked {_mib(run.charged)} with up to {run.waiters} waiting; peak grew {_mib(run.grew)}; '
        f"alice's served {run.served(mine)}/12, the others' {run.served(theirs)}/3 in {run.took:.0f}s; {run.outcomes}"
    )
    assert alice <= run.cap, f'one owner held {_mib(alice)} past its {_mib(run.cap)} cap'
    unserved = [i for i in mine if run.outcomes[i] != _SERVED]
    # A memory refusal: its own class where the head has one, else the words every cap shared before it
    not_memory = [
        run.outcomes[i] for i in unserved if run.classes[i] != _MEMORY_CLASS and _MEMORY_WORDS not in run.outcomes[i]
    ]
    assert not not_memory, f"the owner's unserved callers were not told it is the memory limit: {not_memory}"
    # Where the class exists, the words name the limit that held them: this pipeline's (the owner's) share
    unnamed = [
        run.outcomes[i] for i in unserved if run.classes[i] == _MEMORY_CLASS and _OWNER_CAP_WORDS not in run.outcomes[i]
    ]
    assert not unnamed, f"the owner's unserved callers were not told it is the pipeline's share: {unnamed}"
    assert run.served(theirs) == 3, f'other owners were not served: {[run.outcomes[i] for i in theirs]}'
    assert run.grew < run.pool + 256 * 2**20, f'the process grew {_mib(run.grew)} past a {_mib(run.pool)} pool + 256'
