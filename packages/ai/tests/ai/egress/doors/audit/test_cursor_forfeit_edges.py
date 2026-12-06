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
Doors audit, DA-24's re-audit (Status 23:08): the edges of the forfeit path past test_cursor_reply_lost.py.

The rule under test: no node may receive row N+1 without having received row N,
and none is told "read to its end" with rows unread.

A. The node vanishes right after sending a fetch (its socket closed before the
   reply is written, or a moment after): the listener's write may succeed into
   a socket the node no longer reads. A new connection for the same engine then
   fetches the same cursor: row N again, or cursor_gone in words, never N+1.
   Raw protocol: what a client without the node side's discipline would see.
B. Two connections fetch the same handle's cursor at once (Proxy's open edge
   F39): every row the database moved past reaches one of them, each sees its
   rows in order, and neither is told the end while rows are unread.
C. The node's own fetch gives up (DOOR_REPLY_TIMEOUT, shortened) while the
   server completes it: through the real NodeDatabase and gateway, the node's
   cursor raises, every later page raises cursor_gone, and it never yields row 3.

Live: ``RR_TEST_PG_DSN``.
"""

from __future__ import annotations

import contextlib
import threading
import time
from typing import Any, Dict, List

import pytest

from ai.egress.doors import encode_message
from tests.ai.egress.doors.audit.test_cursor_reply_lost import _Cursor, _listening, _no_row_skipped, _said
from tests.ai.egress.doors.audit.test_memory_error_in_listener import _Client

#: Small rows: a reply that fits a socket's buffer, so a write to a vanished node can still "succeed".
_SMALL = "SELECT g AS n, 'x' AS v FROM pg_catalog.generate_series(1, 5) AS g"

#: Many small rows, for two connections to interleave on.
_MANY = "SELECT g AS n, 'x' AS v FROM pg_catalog.generate_series(1, 200) AS g"


class _SmallCursor(_Cursor):
    """Proxy's node cursor over ``sql`` instead of its 2 MB rows."""

    def __init__(self, port: int, sql: str) -> None:
        self.port = port
        self.client = _Client(port, 'token-1')
        self.handle = self.ask('gw.open', {'instance': 'i1', 'door': 'database'})['body']['handle']
        opened = self.ask('gw.db.cursor_open', {'handle': self.handle, 'sql': sql})
        assert opened.get('success'), opened
        self.id = opened['body']['cursorId']
        self.got: List[int] = []


# ==== A. The node vanishes right after its fetch ======================================================================


#: Status's ruling on DA-26 (23:55): LOW, follow-up F41. The listener's write succeeds into a socket the node never
#: reads, and the protocol has no acknowledgement of delivered rows; no rocketlib node can hit it (its cursor never
#: fetches after a dropped connection); required before any second door client.
_F41 = 'F41 (DA-26): no acknowledgement of delivered rows; a raw client that vanishes after the write can skip a row'


@pytest.mark.parametrize('rows', ['small', 'large'])
@pytest.mark.parametrize('linger', [0.0, pytest.param(0.2, marks=pytest.mark.xfail(strict=False, reason=_F41))])
def test_a_fetch_whose_node_vanished_before_reading_never_lets_a_new_connection_skip_a_row(rows, linger):
    """Fetch row 1; send the fetch of row 2 and close at once (or after ``linger`` s); a new connection: 2 or gone."""
    with _listening() as port:
        node = _SmallCursor(port, _SMALL) if rows == 'small' else _Cursor(port)
        first = node.fetch()
        assert first.get('success'), first
        # The fetch of row 2, its reply never read: the socket goes as soon as the request is out
        sock = node.client._sock
        node.client._seq += 1
        sock.sendall(
            encode_message(
                {
                    'seq': node.client._seq,
                    'command': 'gw.db.cursor_fetch',
                    'arguments': {'correlationId': 'l0', 'handle': node.handle, 'cursorId': node.id, 'maxRows': 1},
                }
            )
        )
        if linger:
            time.sleep(linger)
        with contextlib.suppress(OSError):
            sock.close()
        time.sleep(1.0)  # the listener writes (or fails to) to the vanished socket
        node.reconnect()
        after = node.fetch()
        read = node.finish()
    print(f'\n{rows}, linger {linger}s: got {node.got}; the fetch after the vanished one: {_said(after)}')
    _no_row_skipped(node.got)
    if not after.get('success'):
        assert after['body']['error'].get('kind') == 'cursor_gone', after
    assert read.get('success'), f'the handle no longer reads: {read}'


# ==== B. Two connections fetch one handle's cursor at once (F39) =======================================================


def test_two_connections_fetching_one_cursor_at_once_lose_no_row_and_see_none_out_of_order():
    """Every row moved past reaches one of them; each sees its rows ascending; no end is told with rows unread."""
    with _listening() as port:
        node = _SmallCursor(port, _MANY)
        other = _Client(port, 'token-1')
        got: Dict[str, List[int]] = {'a': [], 'b': []}
        ends: Dict[str, int] = {'a': 0, 'b': 0}
        refusals: Dict[str, List[Any]] = {'a': [], 'b': []}
        start = threading.Barrier(2)

        def drain(name: str, client: _Client) -> None:
            start.wait()
            for _ in range(400):
                reply = client.ask(
                    'gw.db.cursor_fetch',
                    {'correlationId': 'l0', 'handle': node.handle, 'cursorId': node.id, 'maxRows': 1},
                )
                if not reply.get('success'):
                    error = reply['body']['error']
                    refusals[name].append(error.get('kind'))
                    if error.get('kind') == 'busy':
                        continue
                    return
                body = reply['body']
                got[name].extend(row['n'] for row in body.get('rows') or [])
                if body.get('done'):
                    ends[name] = len(got['a']) + len(got['b'])
                    return

        threads = [
            threading.Thread(target=drain, args=('a', node.client)),
            threading.Thread(target=drain, args=('b', other)),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(300)
        other.close()
        node.finish()
    both = sorted(got['a'] + got['b'])
    kinds = {name: sorted(set(k for k in refusals[name] if k)) for name in refusals}
    print(
        f'\nA got {len(got["a"])} rows, B {len(got["b"])}; together {len(both)} of 200; '
        f'refusals A {kinds["a"]} ({len(refusals["a"])}), B {kinds["b"]} ({len(refusals["b"])}); ends seen at {ends}'
    )
    for name in got:
        assert got[name] == sorted(got[name]), f'connection {name} saw rows out of order: {got[name][:40]}'
    assert len(both) == len(set(both)), 'a row was answered twice'
    assert both == list(range(1, len(both) + 1)), (
        f'a row the database moved past reached neither: missing {sorted(set(range(1, max(both or [0]) + 1)) - set(both))[:20]}'
    )
    for name, at in ends.items():
        assert at in (0, 200), f'connection {name} was told the end with {200 - at} rows unread by either'


# ==== C. The node's own fetch gives up while the server completes it ===================================================


def test_a_node_fetch_that_times_out_while_the_server_completes_never_yields_a_later_row(monkeypatch):
    """Through NodeDatabase: the late fetch raises; every later page raises cursor_gone; row 2 or 3 is never yielded."""
    from tests.ai.egress.doors.test_door_end_to_end import PG_DSN, _Door

    if not PG_DSN:
        pytest.skip('Set RR_TEST_PG_DSN')
    import ai.egress.client as client
    from ai.egress.doors.database import DatabaseBackend
    from rocketlib.doors import DoorError, DoorQueryError

    rig = _Door(PG_DSN)
    try:
        real = DatabaseBackend._OPS['cursor_fetch']  # call() dispatches through this table, not the attribute
        calls = {'n': 0}

        def late(self, args):
            calls['n'] += 1
            if calls['n'] == 2:
                time.sleep(4.0)  # the server completes, after the node has given up
            return real(self, args)

        monkeypatch.setitem(DatabaseBackend._OPS, 'cursor_fetch', late)
        monkeypatch.setattr(client, 'DOOR_REPLY_TIMEOUT', 2.0)
        yielded: List[Any] = []
        told: List[str] = []
        pages = rig.db.cursor(_SMALL, page_rows=1, timeout=60)
        yielded.extend(next(pages))
        for _ in range(3):
            try:
                yielded.extend(next(pages))
            except StopIteration:
                told.append('StopIteration')
                break
            except DoorQueryError as exc:
                told.append(f'DoorQueryError[{exc.kind}]: {exc}')
            except DoorError as exc:
                told.append(f'DoorError: {exc}')
            time.sleep(3.0 if len(told) == 1 else 0.1)  # let the late reply arrive and be thrown away
        pages.close()
    finally:
        rig.close()
    ns = [row[0] if isinstance(row, (list, tuple)) else row.get('n') for row in yielded]
    print(f'\nyielded rows {ns}; then told {told}')
    assert ns == [1], f'the node yielded rows {ns} after its fetch of row 2 gave up'
    assert told and 'StopIteration' not in told, f'the node was told the end with rows unread: {told}'
    assert all('cursor_gone' in t for t in told[1:]), f'a later page was not told cursor_gone: {told}'
