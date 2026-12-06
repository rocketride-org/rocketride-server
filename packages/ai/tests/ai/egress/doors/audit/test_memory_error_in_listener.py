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
Doors audit, Status's ruling of 22:00 on DA-13's floor run: a MemoryError inside a cursor fetch, through the listener.

On a host out of commit, one caller's ``gw.db.cursor_fetch`` raised a Python
MemoryError in the listener and was told "the database door failed on the
server; the server log names the cause". This makes that happen at will, at two
points of the fetch: while a row is shaped (after its pool charge has left the
row's account, before it reaches the pending rows'), and as the page's rows are
handed to the reply (after the page's bytes are handed to it). It asserts what
Status asked: the node is told in those words; the listener stays healthy (the
same handle and a new one still answer); and every byte that caller's fetch
charged to the pool is released once the handle is closed.

Live: ``RR_TEST_PG_DSN``.
"""

from __future__ import annotations

import asyncio
import os
import socket
import threading
import time
from typing import Any, Dict

import pytest

from ai.account.models import AccountInfo
from ai.egress.doors import decode_message, encode_message, frame_length
from ai.egress.doors.targets import Target, TargetResolver
from tests.ai.egress.doors.test_service import FakeAccount, FakeEngine, FakeIdentity, _control

#: Three rows of 5 MB: each its own charge, a page of one row.
_SQL = "SELECT g AS n, pg_catalog.repeat('k', 5000000) AS v FROM pg_catalog.generate_series(1, 3) AS g"

#: The words a node is given for an error the listener did not expect (service.TRANSPORT_MESSAGE).
_WORDS = 'failed on the server'


class _OneDatabase(TargetResolver):
    def __init__(self, dsn: str) -> None:
        super().__init__(environ={}, root=lambda: '.')
        self._dsn = dsn

    async def target_for(self, account: Any, scope: Any, *, create: bool = True) -> Target:
        org = scope.org_id
        return Target(key=f'audit:{org}', kind='org', owner_id=org, org_id=org, dialect='postgresql', url=self._dsn)


class _Client:
    def __init__(self, port: int, token: str) -> None:
        self._sock = socket.create_connection(('127.0.0.1', port), timeout=120)
        self._seq = 0
        assert self.ask('gw.hello', {'token': token})['success']

    def ask(self, command: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        self._seq += 1
        self._sock.sendall(encode_message({'seq': self._seq, 'command': command, 'arguments': arguments}))
        return decode_message(self._recv(frame_length(self._recv(4))))[0]

    def _recv(self, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = self._sock.recv(min(n - len(buf), 1 << 20))
            if not chunk:
                raise ConnectionError('the listener closed the connection')
            buf += chunk
        return bytes(buf)

    def close(self) -> None:
        self._sock.close()


@pytest.fixture
def listener():
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN')
    from ai.egress.doors.database import DatabaseBackend
    from ai.egress.doors.service import DoorsService

    engine = FakeEngine()
    for i in range(2):
        caller = AccountInfo(
            userId=f'u{i}', organization={'id': 'org-m', 'name': 'org-m', 'permissions': [], 'teams': []}
        )
        control = _control(control_id=f'=control/m{i}', key=f'=control/m{i}', userId=f'u{i}', orgId='org-m')
        engine.admit(f'm{i}', control, caller)
    loop = asyncio.new_event_loop()
    ready, port_box = threading.Event(), []

    def run_loop():
        asyncio.set_event_loop(loop)
        service = DoorsService(
            identity=FakeIdentity(),
            engine_of={'e1': engine}.get,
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
    yield port_box[0]
    loop.call_soon_threadsafe(loop.stop)
    thread.join(30)


def _once(monkeypatch, module, name: str) -> Dict[str, int]:
    """Make ``module.name`` raise MemoryError on its first call only; returns the count of raises."""
    real = getattr(module, name)
    raised = {'n': 0}

    def failing(*args, **kwargs):
        if raised['n'] == 0:
            raised['n'] += 1
            raise MemoryError()
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, failing)
    return raised


def _ns(reply: Dict[str, Any]) -> Any:
    """The row numbers a fetch answered, or its error."""
    if not reply.get('success'):
        return reply.get('body')
    return [row['n'] if isinstance(row, dict) else row for row in reply['body'].get('rows') or []]


def _settled(memory, baseline: int, seconds: float = 10.0) -> int:
    end = time.monotonic() + seconds
    while time.monotonic() < end and memory.used != baseline:
        time.sleep(0.05)
    return memory.used


@pytest.mark.parametrize('point', ['_as_row', '_reply_rows'])
def test_a_memory_error_in_a_cursor_fetch_is_told_in_words_releases_its_charge_and_leaves_the_listener_healthy(
    listener, monkeypatch, point
):
    """Told "failed on the server"; the same handle and a new one still answer; the pool back to where it was."""
    from ai.egress.doors import database
    from ai.egress.doors.memory import MEMORY

    baseline = MEMORY.used
    client = _Client(listener, 'token-1')
    try:
        handle = client.ask('gw.open', {'instance': 'i1', 'correlationId': 'm0', 'door': 'database'})['body']['handle']
        opened = client.ask('gw.db.cursor_open', {'correlationId': 'm0', 'handle': handle, 'sql': _SQL})
        assert opened.get('success'), opened
        cursor = opened['body']['cursorId']
        first = client.ask(
            'gw.db.cursor_fetch', {'correlationId': 'm0', 'handle': handle, 'cursorId': cursor, 'maxRows': 1}
        )
        assert first.get('success'), first
        raised = _once(monkeypatch, database, point)
        failed = client.ask(
            'gw.db.cursor_fetch', {'correlationId': 'm0', 'handle': handle, 'cursorId': cursor, 'maxRows': 1}
        )
        during = MEMORY.used
        after = client.ask(
            'gw.db.cursor_fetch', {'correlationId': 'm0', 'handle': handle, 'cursorId': cursor, 'maxRows': 1}
        )
        same = client.ask('gw.db.read', {'correlationId': 'm0', 'handle': handle, 'sql': 'SELECT 1 AS one'})
        closed = client.ask('gw.close', {'correlationId': 'm0', 'handle': handle})
        left = _settled(MEMORY, baseline)
        other = _Client(listener, 'token-1')
        try:
            fresh = other.ask('gw.open', {'instance': 'i1', 'correlationId': 'm1', 'door': 'database'})['body'][
                'handle'
            ]
            new = other.ask('gw.db.read', {'correlationId': 'm1', 'handle': fresh, 'sql': 'SELECT 1 AS one'})
            other.ask('gw.close', {'correlationId': 'm1', 'handle': fresh})
        finally:
            other.close()
    finally:
        client.close()
    print(
        f'\n{point}: raised {raised["n"]}; told {failed.get("message")!r} {failed.get("body")!r}; '
        f'pool {baseline} before, {during} after the error, {left} once closed; first fetch {_ns(first)}, next fetch {_ns(after)}; '
        f'same handle read ok={same.get("success")}; close ok={closed.get("success")}; new handle read ok={new.get("success")}'
    )
    assert raised['n'] == 1, 'the injected MemoryError never ran: the fetch took another path'
    assert not failed.get('success') and _WORDS in str(failed), f'the node was not told in words: {failed}'
    assert same.get('success'), f'the same handle no longer answers: {same}'
    assert new.get('success'), f'a new handle on the listener does not answer: {new}'
    # A fetch told only that the door failed must not have moved the cursor past a row the node never got
    if after.get('success'):
        assert _ns(after)[:1] == [2], f'row 2 was skipped: told only {_WORDS!r}, the next fetch answered {_ns(after)}'
    assert left == baseline, f'the pool holds {left - baseline} bytes of that caller after its handle closed'
