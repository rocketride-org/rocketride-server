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
Doors audit DA-24: a cursor's page the node never got closes the cursor, and its next fetch says why.

Status's rule: once the database cursor has advanced, any failure before the
reply is handed over closes the door's cursor, and the node's next fetch on it
is told ``cursor_gone`` with the cause; no path leaves a cursor open past rows
the node never received. Through a real listener, each step between the
FETCH and the node having the rows is made to fail:

- the reply of a fetch the database failed (the cursor closed already) fails
  as it is built;
- a cancel lands there: the watchdog past the fetch's timeout (as the reply is
  built, and as the cursor's idle bound is set after the FETCH, before and
  past the cancel's grace), or the handle's close;
- the frame is lost: the node's connection drops as it is written, the frame
  cannot be encoded (a MemoryError), or it fails part way;
- the rows over one page, kept for ``gw.page``, are lost: dropped by the next
  fetch, expired, their page's frame lost, or never kept (the binding's cap).

Each asserts that no row is skipped (every row the node got is the next one),
that the next fetch is told ``cursor_gone`` in words, and that the pool's
charge goes back to where it was once the handle closes.

Live: ``RR_TEST_PG_DSN``.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import socket
import threading
import time
from typing import Any, Dict, Iterator, List

import pytest

from ai.account.models import AccountInfo
from ai.egress.doors import encode_message
from tests.ai.egress.doors.audit.test_memory_error_in_listener import _Client, _OneDatabase, _settled
from tests.ai.egress.doors.test_service import FakeAccount, FakeEngine, FakeIdentity, _control

#: Five rows of 2 MB: each over the listener's page in the tests that keep pages (PAGE_BYTES set to 1 MiB).
_SQL = "SELECT g AS n, pg_catalog.repeat('k', 2000000) AS v FROM pg_catalog.generate_series(1, 5) AS g"

#: Bytes a frame of rows is over: what tells a fetch's or a page's frame from a small one (an error, a read of 1).
_ROW_FRAME = 1 << 20

#: The words the door's cursor-gone sentence for a lost page ends with (database._CURSOR_REPLY_LOST).
_OPEN_AGAIN = 'open the cursor again'


@contextlib.contextmanager
def _listening(**options: Any) -> Iterator[int]:
    """A real DoorsService listener on a free port, built with ``options``, for the database door on RR_TEST_PG_DSN."""
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN')
    from ai.egress.doors.database import DatabaseBackend
    from ai.egress.doors.service import DoorsService

    engine = FakeEngine()
    for i in range(2):
        caller = AccountInfo(
            userId=f'u{i}', organization={'id': 'org-l', 'name': 'org-l', 'permissions': [], 'teams': []}
        )
        control = _control(control_id=f'=control/l{i}', key=f'=control/l{i}', userId=f'u{i}', orgId='org-l')
        engine.admit(f'l{i}', control, caller)
    loop = asyncio.new_event_loop()
    ready, port_box, box = threading.Event(), [], {}

    def run_loop():
        asyncio.set_event_loop(loop)
        service = DoorsService(
            identity=FakeIdentity(),
            engine_of={'e1': engine}.get,
            account=FakeAccount(limits={}),
            resolver=_OneDatabase(dsn),
            backends={'database': DatabaseBackend},
            **options,
        )
        server = loop.run_until_complete(asyncio.start_server(service.serve, '127.0.0.1', 0))
        box.update(service=service, server=server)
        port_box.append(server.sockets[0].getsockname()[1])
        ready.set()
        loop.run_forever()

    thread = threading.Thread(target=run_loop, daemon=True)
    thread.start()
    assert ready.wait(30)
    try:
        yield port_box[0]
    finally:
        # The service ends its connections on its own loop before the loop stops, as test_door_end_to_end's rig does:
        # a writer closed on a stopped loop was an unraisable warning (Doors Audit's harness note)
        asyncio.run_coroutine_threadsafe(box['service'].aclose(), loop).result(60)
        box['server'].close()
        loop.call_soon_threadsafe(loop.stop)
        thread.join(30)


class _Cursor:
    """One node's door cursor on a listener: its client, handle and cursor, and every row it was answered."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.client = _Client(port, 'token-1')
        self.handle = self.ask('gw.open', {'instance': 'i1', 'door': 'database'})['body']['handle']
        opened = self.ask('gw.db.cursor_open', {'handle': self.handle, 'sql': _SQL})
        assert opened.get('success'), opened
        self.id = opened['body']['cursorId']
        self.got: List[int] = []

    def ask(self, command: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """One request on the current connection, as binding l0."""
        return self.client.ask(command, {'correlationId': 'l0', **arguments})

    def fetch(self, max_rows: int = 1, **more: Any) -> Dict[str, Any]:
        """A fetch, its rows (and those of each gw.page it names) recorded in order."""
        reply = self.ask(
            'gw.db.cursor_fetch', {'handle': self.handle, 'cursorId': self.id, 'maxRows': max_rows, **more}
        )
        self.record(reply)
        return reply

    def page(self, cursor: str) -> Dict[str, Any]:
        """A gw.page, its rows recorded."""
        reply = self.ask('gw.page', {'handle': self.handle, 'cursor': cursor})
        self.record(reply)
        return reply

    def record(self, reply: Dict[str, Any]) -> None:
        if reply.get('success'):
            self.got.extend(row['n'] for row in reply['body'].get('rows') or [])

    def reconnect(self) -> None:
        """A new connection for the same engine: the handle is the engine's, and outlives the old one."""
        with contextlib.suppress(OSError):
            self.client.close()
        self.client = _Client(self.port, 'token-1')

    def finish(self) -> Dict[str, Any]:
        """The same handle still reads; then it closes. Returns the read's reply."""
        read = self.ask('gw.db.read', {'handle': self.handle, 'sql': 'SELECT 1 AS one'})
        self.ask('gw.close', {'handle': self.handle})
        with contextlib.suppress(OSError):
            self.client.close()
        return read


def _gone_words(reply: Dict[str, Any]) -> str:
    """The words of a ``cursor_gone`` reply; fails the test for any other."""
    assert not reply.get('success'), f'the fetch after the lost page was answered rows: {reply}'
    error = reply['body']['error']
    assert error.get('kind') == 'cursor_gone', f'the fetch after the lost page was not told cursor_gone: {error}'
    assert error.get('message'), 'cursor_gone came with no words'
    return error['message']


def _no_row_skipped(got: List[int]) -> None:
    """Every row the node got is the next one: none of the rows the database moved past is skipped."""
    assert got == list(range(1, len(got) + 1)), f'a row was skipped: the node got rows {got}'


def _first_call(monkeypatch, module, name: str, before) -> Dict[str, int]:
    """Make ``module.name`` run ``before(*args)`` on its first call only, then itself; returns the count of runs."""
    real = getattr(module, name)
    ran = {'n': 0}

    def wrapped(*args, **kwargs):
        if ran['n'] == 0:
            ran['n'] += 1
            before(*args)
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, wrapped)
    return ran


def _frame_size(parts) -> int:
    return sum(len(part) for part in parts)


def _said(reply: Any) -> Any:
    """What a reply told the node, for the printout: its row numbers (and page cursor), its error, or the exception."""
    if not isinstance(reply, dict):
        return reply
    body = reply.get('body') or {}
    if not reply.get('success'):
        return body.get('error')
    rows = [row['n'] for row in body.get('rows') or []]
    return {'rows': rows, 'cursor': bool(body.get('cursor'))}


# ==== 1. The reply of a fetch the database failed, failing as it is built ===========================================


def test_a_fetch_the_database_failed_whose_reply_then_fails_tells_the_next_fetch_why(monkeypatch):
    """The cursor closed in the database's words before the rows' reply failed: the next fetch says so."""
    from ai.egress.doors import database
    from ai.egress.doors.memory import MEMORY

    baseline = MEMORY.used
    with _listening() as port:
        node = _Cursor(port)
        assert node.fetch().get('success')
        # The FETCH answers row 2, then the cursor's idle bound fails in the database (the cursor closes in its
        # words, the rows read so far answered), and building that answer fails
        monkeypatch.setattr(database, '_pg_idle_statement', lambda seconds: 'SELECT 1 / 0')
        failing = {'n': 0}
        real_rows = database._reply_rows

        def rows_fail(rows):
            if failing['n'] == 0:
                failing['n'] += 1
                raise MemoryError()
            return real_rows(rows)

        monkeypatch.setattr(database, '_reply_rows', rows_fail)
        failed = node.fetch()
        after = node.fetch()
        read = node.finish()
    left = _settled(MEMORY, baseline)
    print(f'\ntold {_said(failed)}; next fetch {_said(after)}; rows {node.got}; pool {left - baseline}')
    assert failing['n'] == 1, 'the reply of the failed fetch was never built: the fetch took another path'
    assert not failed.get('success') and 'failed on the server' in str(failed)
    words = _gone_words(after)
    assert 'division by zero' in words, words
    _no_row_skipped(node.got)
    assert read.get('success'), read
    assert left == baseline, f'the pool holds {left - baseline} bytes of that caller after its handle closed'


# ==== 2. A cancel between the FETCH and the reply ====================================================================


@pytest.mark.parametrize(
    'point, seconds',
    [('_reply_rows', 2.5), ('_pg_idle_statement', 2.5), ('_pg_idle_statement', 4.5)],
    ids=['as_the_reply_is_built', 'before_the_idle_bound', 'past_the_cancel_grace'],
)
def test_the_watchdog_between_the_fetch_and_its_reply_never_skips_a_row(monkeypatch, point, seconds):
    """
    The watchdog fires after the FETCH, before the reply: the rows are answered, or the next fetch says why.

    Past the cancel's grace (CANCEL_GRACE_SECONDS) the connections are cut
    under the step, the fetch fails, and the node is told it timed out: the
    handle's next backend tells the next fetch that, in words.
    """
    from ai.egress.doors import database
    from ai.egress.doors.memory import MEMORY

    baseline = MEMORY.used
    with _listening(watchdog_grace=0.2) as port:
        node = _Cursor(port)
        assert node.fetch().get('success')
        # The fetch's own timeout is 1 s: the step sleeps past it and the grace, so the watchdog fires there
        ran = _first_call(monkeypatch, database, point, lambda *_: time.sleep(seconds))
        failed = node.fetch(timeout=1)
        after = node.fetch()
        read = node.finish()
    left = _settled(MEMORY, baseline)
    print(f'\n{point}: told {_said(failed)}; next fetch {_said(after)}; rows {node.got}; pool {left - baseline}')
    assert ran['n'] == 1, 'the step never ran: the fetch took another path'
    _no_row_skipped(node.got)
    words = _gone_words(after)
    if not failed.get('success'):
        assert 'ran past its 1 s timeout' in words and _OPEN_AGAIN in words, words
    assert read.get('success'), read
    assert left == baseline, f'the pool holds {left - baseline} bytes of that caller after its handle closed'


def test_a_close_between_the_fetch_and_its_reply_never_skips_a_row(monkeypatch):
    """The handle's close lands as the reply is built: the rows are answered or the handle is gone, never row 3."""
    from ai.egress.doors import database
    from ai.egress.doors.memory import MEMORY

    baseline = MEMORY.used
    with _listening() as port:
        node = _Cursor(port)
        assert node.fetch().get('success')
        closer = _Client(port, 'token-1')

        def close_now(*_):
            # The close's request goes out from another connection and its cancel lands while the reply is built
            closer._seq += 1
            arguments = {'correlationId': 'l0', 'handle': node.handle}
            closer._sock.sendall(encode_message({'seq': closer._seq, 'command': 'gw.close', 'arguments': arguments}))
            time.sleep(0.5)

        ran = _first_call(monkeypatch, database, '_reply_rows', close_now)
        failed = node.fetch()
        after = node.fetch()
        # The door opens again (rocketlib's reopen on handle_gone): the old cursor is gone there too, in words
        node.handle = node.ask('gw.open', {'instance': 'i1', 'door': 'database'})['body']['handle']
        again = node.fetch()
        read = node.finish()
        closer.close()
    left = _settled(MEMORY, baseline)
    print(f'\ntold {_said(failed)}; same handle {_said(after)}; reopened {_said(again)}; rows {node.got}')
    assert ran['n'] == 1, 'the reply was never built: the fetch took another path'
    _no_row_skipped(node.got)
    assert not after.get('success'), f'the closed handle answered rows: {after}'
    _gone_words(again)
    assert read.get('success'), read
    assert left == baseline, f'the pool holds {left - baseline} bytes of that caller after its handle closed'


# ==== 3. The frame lost ==============================================================================================


@pytest.mark.parametrize('how', ['drop', 'drop_at_end', 'encode', 'cut'])
def test_a_fetch_whose_frame_is_lost_closes_its_cursor_and_the_next_fetch_says_why(monkeypatch, how):
    """The node's connection drops as the rows' frame is written, or the frame fails: the next fetch says why."""
    from ai.egress.doors import service
    from ai.egress.doors.memory import MEMORY

    baseline = MEMORY.used
    with _listening() as port:
        node = _Cursor(port)
        assert node.fetch().get('success')
        lost = {'n': 0}
        if how == 'encode':
            real_encode = service.encode_parts

            def encode(header, data=None):
                body = header.get('body') if isinstance(header, dict) else None
                if lost['n'] == 0 and isinstance(body, dict) and body.get('rows'):
                    lost['n'] += 1
                    raise MemoryError()
                return real_encode(header, data)

            monkeypatch.setattr(service, 'encode_parts', encode)
        else:
            real_slices = service._write_slices
            sock = node.client._sock

            def slices(parts):
                if lost['n'] or _frame_size(parts) < _ROW_FRAME:
                    yield from real_slices(parts)
                    return
                lost['n'] += 1
                for piece in real_slices(parts):
                    yield piece
                    break
                if how.startswith('drop'):
                    # The node's side goes, and the write fails as a dropped connection's does
                    sock.shutdown(socket.SHUT_RDWR)
                    raise ConnectionResetError('the node dropped the connection')
                raise MemoryError()

            monkeypatch.setattr(service, '_write_slices', slices)
        try:
            # drop_at_end: the fetch reads the rest, and the cursor closes as read to its end before its frame is lost
            failed: Any = node.fetch(10 if how == 'drop_at_end' else 1)
        except (ConnectionError, OSError) as error:
            failed = type(error).__name__
        if how != 'encode':
            node.reconnect()
        after = node.fetch()
        read = node.finish()
    left = _settled(MEMORY, baseline)
    print(f'\n{how}: told {_said(failed)}; next fetch {_said(after)}; rows {node.got}; pool {left - baseline}')
    assert lost['n'] == 1, 'the frame was never lost: the fetch took another path'
    if how == 'encode':
        assert not failed.get('success') and 'failed on the server' in str(failed), failed
    words = _gone_words(after)
    expected = (
        "the node's connection closed" if how.startswith('drop') else 'the listener failed while it wrote the reply'
    )
    assert expected in words and _OPEN_AGAIN in words, words
    _no_row_skipped(node.got)
    assert read.get('success'), read
    assert left == baseline, f'the pool holds {left - baseline} bytes of that caller after its handle closed'


# ==== 4. The rows kept for gw.page lost ==============================================================================


@pytest.mark.parametrize('how', ['next_fetch', 'expired', 'page_dropped', 'not_kept'])
def test_rows_kept_for_gw_page_that_are_lost_close_the_cursor_and_the_next_fetch_says_why(monkeypatch, how):
    """A fetch of two 2 MB rows over 1 MiB pages: its second row, kept for gw.page, is lost; the next fetch says why."""
    from ai.egress.doors import service
    from ai.egress.doors.memory import MEMORY

    options: Dict[str, Any] = {'page_bytes': 1 << 20}
    if how == 'expired':
        options['page_ttl'] = 0.5
    if how == 'not_kept':
        options['max_binding_parked_bytes'] = 1
    baseline = MEMORY.used
    with _listening(**options) as port:
        node = _Cursor(port)
        assert node.fetch().get('success')
        told: Any = None
        if how == 'not_kept':
            told = node.fetch(2)
        else:
            first = node.fetch(2)
            assert first.get('success') and first['body'].get('cursor'), first
            if how == 'expired':
                time.sleep(1.0)
                told = node.page(first['body']['cursor'])
            elif how == 'page_dropped':
                real_slices = service._write_slices
                sock = node.client._sock

                def slices(parts):
                    if _frame_size(parts) < _ROW_FRAME:
                        yield from real_slices(parts)
                        return
                    sock.shutdown(socket.SHUT_RDWR)
                    raise ConnectionResetError('the node dropped the connection')

                monkeypatch.setattr(service, '_write_slices', slices)
                try:
                    told = node.page(first['body']['cursor'])
                except (ConnectionError, OSError) as error:
                    told = type(error).__name__
                monkeypatch.setattr(service, '_write_slices', real_slices)
                node.reconnect()
        after = node.fetch()
        read = node.finish()
    left = _settled(MEMORY, baseline)
    print(f'\n{how}: told {_said(told)}; next fetch {_said(after)}; rows {node.got}; pool {left - baseline}')
    words = _gone_words(after)
    expected = {
        'next_fetch': 'were dropped before they were read',
        'expired': 'expired unread',
        'page_dropped': "the node's connection closed",
        'not_kept': 'could not keep the rest of its rows',
    }[how]
    assert expected in words and _OPEN_AGAIN in words, words
    _no_row_skipped(node.got)
    assert read.get('success'), read
    assert left == baseline, f'the pool holds {left - baseline} bytes of that caller after its handle closed'
