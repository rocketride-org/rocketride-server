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
What the doors' byte pool charges for a reply against what the process holds.

One row. The pool charges a text or json row 2.0x (3.0x json) its wire bytes.
CPython holds a str at 1, 2 or 4 bytes a character by its widest one, and json
escapes characters, so the charge has to cover the widest form. One row of
about 20 MB on the wire per case (text or json, a read or a cursor page): the
process's peak growth must stay within the pool's peak charge + 32 MiB.

A row of 20 MB of text with and without a 10-byte bytea: the same bound holds
either way (the bytea's value must not keep the row's whole buffer uncharged).

Graph replies. A graph door reply stays charged while the server holds it.
Four callers on four connections each send one graph read of ~30 MiB and do
not read the reply: the server holds the replies; the pool's charge and the
process's working set are sampled, and the charge must cover the working set
held to within 64 MiB.

Each case in its own process (the peak is the process's): ``-k`` one case.
Small pool: run with ``RR_DOORS_MEMORY_BYTES=1``. Live: ``RR_TEST_PG_DSN``;
the graph case also ``RR_AUDIT_GRAPH_DSN_A`` (an AGE database with graph g_audit).
"""

from __future__ import annotations

import asyncio
import os
import socket
import threading
import time
from typing import Any, Callable, Dict, List, Tuple

import pytest

from ai.account.models import AccountInfo
from ai.egress.doors import decode_message, encode_message, frame_length
from ai.egress.doors.targets import Target, TargetResolver
from tests.ai.egress.doors.test_service import FakeAccount, FakeEngine, FakeIdentity, _control

#: (character expression, suffix, characters for text, for json): about 20 MB on the wire, or under the 64 MiB
#: result cap where each character is escaped in the reply (U+0001 is six bytes in its JSON)
_SHAPES: Dict[str, Tuple[str, str, int, int]] = {
    # name: (repeated char, suffix, n for text, n for json)
    'ascii': ("'k'", '', 20_000_000, 20_000_000),
    'ascii+emoji': ("'k'", ' || pg_catalog.chr(128512)', 20_000_000, 20_000_000),
    'newlines': ('pg_catalog.chr(10)', '', 20_000_000, 10_000_000),
    'u0001': ('pg_catalog.chr(1)', '', 3_400_000, 3_400_000),
    'u0001+emoji': ('pg_catalog.chr(1)', ' || pg_catalog.chr(128512)', 3_400_000, 3_400_000),
}


def _sql(shape: str, form: str) -> str:
    char, suffix, n_text, n_json = _SHAPES[shape]
    value = f'pg_catalog.repeat({char}, {n_text if form == "text" else n_json}){suffix}'
    return f'SELECT {value} AS v' if form == 'text' else f'SELECT pg_catalog.to_json({value}) AS v'


def _peak() -> int:
    """The process's peak resident bytes: Linux's VmHWM, Windows' peak working set."""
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


class _Sampler:
    """The pool's charge (MEMORY.used) and the process's working set, sampled every 2 ms; their peaks."""

    def __init__(self) -> None:
        from ai.egress.doors.memory import MEMORY

        psutil = pytest.importorskip('psutil')
        self._memory, self._proc = MEMORY, psutil.Process()
        self.charged = 0
        self.rss = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.is_set():
            self.charged = max(self.charged, self._memory.used)
            self.rss = max(self.rss, self._proc.memory_info().rss)
            time.sleep(0.002)

    def __enter__(self) -> '_Sampler':
        self._thread.start()
        return self

    def __exit__(self, *_: Any) -> None:
        self._stop.set()
        self._thread.join(5)


def _door():
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN')
    from ai.egress.doors.database import DatabaseBackend

    return DatabaseBackend(
        Target(key='audit:charge', kind='org', owner_id='o', org_id='o', dialect='postgresql', url=dsn)
    )


def _wire_bytes(rows: List[Any]) -> int:
    """The row's value's bytes as they travel: its UTF-8 (text) or its JSON text (json, already text here)."""
    row = rows[0]
    value = row['v'] if isinstance(row, dict) else row[0] if isinstance(row, (list, tuple)) else row
    if isinstance(value, (bytes, bytearray)):
        return len(value)
    if not isinstance(value, str):
        import json

        value = json.dumps(value, ensure_ascii=False)
    return len(value.encode('utf-8'))


def _measure(run: Callable[[Any], List[Any]]) -> Tuple[int, int, int, int]:
    """(peak growth, sampled working-set growth, pool's peak charge, wire bytes) of one operation's reply, held."""
    door = _door()
    try:
        door.call('read', {'sql': 'SELECT 1 AS one'}, None)  # warm the connection
        before_peak, before_rss = _peak(), 0
        with _Sampler() as sampled:
            time.sleep(0.05)
            before_rss = sampled.rss
            rows = run(door)
            time.sleep(0.2)
        grew, rss_grew = _peak() - before_peak, sampled.rss - before_rss
        wire = _wire_bytes(rows)
    finally:
        door.close()
    return grew, rss_grew, sampled.charged, wire


def _read(sql: str) -> Callable[[Any], List[Any]]:
    def run(door: Any) -> List[Any]:
        return door.call('read', {'sql': sql, 'maxRows': 1}, None)[0]['rows']

    return run


def _page(sql: str) -> Callable[[Any], List[Any]]:
    def run(door: Any) -> List[Any]:
        cursor = door.call('cursor_open', {'sql': sql, 'timeout': 120}, None)[0]['cursorId']
        return door.call('cursor_fetch', {'cursorId': cursor, 'maxRows': 1}, None)[0]['rows']

    return run


def _mib(n: int) -> str:
    return f'{n / 2**20:.0f} MiB'


@pytest.mark.slow
@pytest.mark.parametrize('path', ['read', 'cursor'])
@pytest.mark.parametrize('form', ['text', 'json'])
@pytest.mark.parametrize('shape', list(_SHAPES))
def test_what_one_row_holds_against_what_it_is_charged(shape, form, path):
    """Peak growth / the pool's charge for one ~20 MB row; asserts the growth stays within its charge + 32 MiB."""
    sql = _sql(shape, form)
    grew, rss_grew, charged, wire = _measure(_read(sql) if path == 'read' else _page(sql))
    ratio = grew / charged if charged else float('inf')
    print(
        f'\n{shape} {form} {path}: wire {_mib(wire)}; charged {_mib(charged)} ({charged / max(wire, 1):.1f}x wire); '
        f'peak grew {_mib(grew)} ({grew / max(wire, 1):.1f}x wire; sampled {_mib(rss_grew)}); growth/charged {ratio:.2f}'
    )
    assert grew <= charged + 32 * 2**20, f'{shape} {form} {path}: held {_mib(grew)} against {_mib(charged)} charged'


@pytest.mark.slow
@pytest.mark.parametrize('with_bytea', [False, True])
def test_a_small_bytea_beside_a_large_text_pins_no_more_than_its_charge(with_bytea):
    """A 20 MB text row with and without a 10-byte bytea: growth against charge."""
    extra = ", pg_catalog.decode('00112233445566778899', 'hex') AS b" if with_bytea else ''
    sql = f"SELECT pg_catalog.repeat('k', 20000000) AS v{extra}"
    grew, rss_grew, charged, wire = _measure(_read(sql))
    print(
        f'\nbytea={with_bytea}: wire {_mib(wire)}; charged {_mib(charged)} ({charged / max(wire, 1):.1f}x); '
        f'peak grew {_mib(grew)} ({grew / max(wire, 1):.1f}x; sampled {_mib(rss_grew)}); growth/charged '
        f'{grew / charged if charged else float("inf"):.2f}'
    )
    assert grew <= charged + 32 * 2**20, f'bytea={with_bytea}: held {_mib(grew)} against {_mib(charged)} charged'


# ==== Graph replies a caller does not read ===========================================================================


class _Graph(TargetResolver):
    def __init__(self, dsn: str) -> None:
        super().__init__(environ={}, root=lambda: '.')
        self._dsn = dsn

    async def target_for(self, account: Any, scope: Any, *, create: bool = True) -> Target:
        org = scope.org_id
        return Target(key=f'audit:g:{org}', kind='org', owner_id=org, org_id=org, dialect='postgresql', url=self._dsn)


def _frame(seq: int, command: str, arguments: Dict[str, Any]) -> bytes:
    return encode_message({'seq': seq, 'command': command, 'arguments': arguments})


def _recv(sock: socket.socket) -> Dict[str, Any]:
    def exactly(n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = sock.recv(min(n - len(buf), 1 << 20))
            if not chunk:
                raise ConnectionError('closed')
            buf += chunk
        return bytes(buf)

    return decode_message(exactly(frame_length(exactly(4))))[0]


@pytest.mark.slow
def test_graph_replies_a_caller_does_not_read_stay_charged_while_the_server_holds_them():
    """Four ~30 MiB graph replies, unread: the pool's charge while the server holds them, against its growth."""
    dsn = os.environ.get('RR_AUDIT_GRAPH_DSN_A')
    if not dsn:
        pytest.skip('Set RR_AUDIT_GRAPH_DSN_A')
    from ai.egress.doors.graph import GraphBackend
    from ai.egress.doors.memory import MEMORY
    from ai.egress.doors.service import DoorsService

    engine = FakeEngine()
    for i in range(4):
        org = f'org-g{i}'
        caller = AccountInfo(userId=f'g{i}', organization={'id': org, 'name': org, 'permissions': [], 'teams': []})
        engine.admit(
            f'g{i}', _control(control_id=f'=control/g{i}', key=f'=control/g{i}', userId=f'g{i}', orgId=org), caller
        )
    loop = asyncio.new_event_loop()
    ready, box = threading.Event(), {}

    def run_loop():
        asyncio.set_event_loop(loop)
        service = DoorsService(
            identity=FakeIdentity(),
            engine_of={'e1': engine}.get,
            account=FakeAccount(limits={}),
            resolver=_Graph(dsn),
            backends={'graph': GraphBackend},
        )
        server = loop.run_until_complete(asyncio.start_server(service.serve, '127.0.0.1', 0))
        box.update(service=service, port=server.sockets[0].getsockname()[1])
        ready.set()
        loop.run_forever()
        loop.run_until_complete(service.aclose())
        server.close()

    thread = threading.Thread(target=run_loop, daemon=True)
    thread.start()
    assert ready.wait(30)
    socks = []
    cypher = 'UNWIND range(1, 4000000) AS i RETURN collect(i) AS c'
    try:
        for i in range(4):
            sock = socket.create_connection(('127.0.0.1', box['port']), timeout=300)
            # A small receive buffer, so the reply waits in the server, not in this client's kernel buffer
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 64 * 1024)
            sock.sendall(_frame(1, 'gw.hello', {'token': 'token-1'}))
            assert _recv(sock)['success']
            sock.sendall(_frame(2, 'gw.open', {'instance': 'i1', 'correlationId': f'g{i}', 'door': 'graph'}))
            handle = _recv(sock)['body']['handle']
            socks.append((sock, handle, f'g{i}'))
        before = _peak()
        with _Sampler() as sampled:
            before_rss = sampled.rss
            for sock, handle, cid in socks:
                sock.sendall(
                    _frame(
                        3,
                        'gw.graph.query',
                        {'correlationId': cid, 'handle': handle, 'cypher': cypher, 'graph': 'g_audit', 'timeout': 120},
                    )
                )
            # The four operations run and end; their replies wait, unread, in the server
            charged_while_held, rss_while_held = [], []
            for _ in range(60):
                time.sleep(0.5)
                charged_while_held.append(MEMORY.used)
                rss_while_held.append(sampled.rss)
            peak_charge_during_ops = sampled.charged
        grew = _peak() - before
        held_rss = rss_while_held[-1] - before_rss
        held_charge = charged_while_held[-1]
        sizes = []
        for sock, _, _ in socks:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
            reply = _recv(sock)
            body = reply.get('body') or {}
            sizes.append(len(str(body)) if reply.get('success') else f'refused: {str(body)[:120]}')
    finally:
        for sock, _, _ in socks:
            sock.close()
        loop.call_soon_threadsafe(loop.stop)
        thread.join(60)
    print(
        f'\n4 graph replies unread for 30 s: peak grew {_mib(grew)}; working set held {_mib(held_rss)} at the end; '
        f'the pool charged {_mib(held_charge)} at the end (peak {_mib(peak_charge_during_ops)} during the operations); '
        f'reply sizes {sizes}'
    )
    assert held_charge >= held_rss - 64 * 2**20, (
        f'the server holds {_mib(held_rss)} of unread graph replies with {_mib(held_charge)} charged'
    )
