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
The database door end to end: a node's ``self.database`` to a real PostgreSQL and back.

Every piece is the real one but the identity, the task engine's binding
records and the account layer (``test_service``'s fakes): rocketlib's
``NodeDatabase`` sends through ``ai.egress.client.NodeGateway`` (its
``request`` follows every page cursor with ``gw.page``) over a loopback
socket to ``DoorsService.serve``, which runs each operation on a real
``DatabaseBackend`` on ``RR_TEST_PG_DSN``. Before these tests no test sent one
large row this way, and a single row over PAGE_BYTES failed every read,
execute and cursor fetch: the reply named a page cursor with nothing behind
it, and ``gw.page`` refused it.

The matrix: each operation (``read``, ``execute``, a cursor read to its end)
by each type (text, bytea, json) by each row size, the value generated in SQL
and compared, byte for byte, with what the node gets (and with the database's
own md5 of it). A row size is the row's bytes as the listener counts them for
its pages (its JSON and a comma, ``service._row_bytes``), so ``1 MiB - 1`` and
``1 MiB + 1`` stand on each side of PAGE_BYTES exactly; the column's name is
chosen so that a bytea row (base64, four characters per three bytes) lands on
the byte too. Many small rows (3,000 of 1 KiB) cross page boundaries in every
operation. The module is one xdist group, so its cells run serially on one
worker. The 50 MB cases (the value is 50,000,000 bytes) are marked
``slow`` (``-m "not slow"`` skips them): text and json come back whole; a
bytea of 50 MB is over the 64 MiB result cap as the database writes it (hex,
two characters a byte), and is refused in words.

After every operation the listener holds no unread pages: no cursor is left
behind.

Live: ``RR_TEST_PG_DSN``; skipped without it.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import threading
import time
from typing import Any, Dict, Iterator, List, Tuple

import pytest

from ai.account.models import AccountInfo
from ai.egress.doors import PAGE_BYTES
from ai.egress.doors.targets import Target, TargetResolver

from .test_service import FakeAccount, FakeEngine, FakeIdentity, _control

PG_DSN = os.environ.get('RR_TEST_PG_DSN')

#: Every test here opens the shared tenant (``live_pg``), so the doors' conftest puts each in the doors-live-shared
#: xdist group: under ``--dist loadgroup`` one worker runs every cell, one at a time, on one listener, so at most one
#: 50 MB value is in memory at once, and no other live doors test runs beside them.
pytestmark = [
    pytest.mark.skipif(not PG_DSN, reason='Set RR_TEST_PG_DSN to run the door end to end on PostgreSQL'),
    pytest.mark.live_pg,
]

#: The binding the node's door sends under, alice's on engine e1 (token-1 in test_service's TOKENS).
BINDING = 'a1'

ALICE = AccountInfo(userId='alice', organization={'id': 'org-1', 'name': 'org-1', 'permissions': [], 'teams': []})

MIB = 1024 * 1024

#: The row sizes on the listener's count, by the name a cell carries.
ROW_SIZES = {
    '0.5MiB': MIB // 2,
    '1MiB-1': PAGE_BYTES - 1,
    '1MiB+1': PAGE_BYTES + 1,
    '2MiB': 2 * MIB,
}

#: The 50 MB cell's value, in bytes (characters for text and json).
BIG_VALUE = 50_000_000

#: The many-rows cell: rows of 1 KiB values, enough to fill three pages and start a fourth.
MANY_ROWS, MANY_VALUE = 3000, 1024

TYPES = ('text', 'bytea', 'json')
OPERATIONS = ('read', 'execute', 'cursor')

#: One period of the bytea values: every byte value, so an encoding that bends any byte shows.
_PERIOD = bytes(range(256))
_PERIOD_HEX = _PERIOD.hex()

#: The bytes a row takes beyond its value with a one-character column name, by type:
#: ``{"v":"..."}``, ``{"v":{"$bytes":"..."}}``, ``{"v":{"v":"..."}}``, and the comma after each.
#: Checked against the listener's own count in every cell, so a change of the wire form fails loudly here.
_OVERHEAD = {'text': 9, 'bytea': 20, 'json': 15}


# ==== The values, in SQL and in Python ===========================================


def _value_sql(kind: str, n: int) -> str:
    """The SQL expression of a value of ``n`` characters (text, json's inner string) or bytes (bytea)."""
    if kind == 'text':
        return f"repeat('k', {n})"
    if kind == 'bytea':
        periods = -(-n // 256)
        return f"substring(decode(repeat('{_PERIOD_HEX}', {periods}), 'hex') from 1 for {n})"
    return f"json_build_object('v', repeat('k', {n}))"


def _expected(kind: str, n: int) -> Any:
    """The value the node must get for ``_value_sql(kind, n)``."""
    if kind == 'text':
        return 'k' * n
    if kind == 'bytea':
        return (_PERIOD * -(-n // 256))[:n]
    return {'v': 'k' * n}


def _digest_sql(kind: str, n: int) -> str:
    """The database's own md5 and length of the value (json: of its inner string)."""
    expr = _value_sql(kind, n)
    if kind == 'json':
        expr = f"({expr})->>'v'"
    return f'SELECT md5({expr}) AS md5, octet_length({expr}) AS length'


def _digest(kind: str, value: Any) -> Tuple[str, int]:
    """The md5 and length of the value the node got, as ``_digest_sql`` reads them."""
    raw = value if kind == 'bytea' else (value['v'] if kind == 'json' else value).encode('utf-8')
    return hashlib.md5(raw).hexdigest(), len(raw)


def _shape(kind: str, row_bytes: int) -> Tuple[int, str]:
    """
    The value length and column name whose row is exactly ``row_bytes`` on the listener's count.

    Text and json are a character a byte; a bytea value of ``3k`` bytes is
    ``4k`` base64 characters, so the column's name (one to four characters)
    takes up what four does not divide.
    """
    if kind != 'bytea':
        return row_bytes - _OVERHEAD[kind], 'v'
    for width in range(1, 5):
        room = row_bytes - _OVERHEAD[kind] - (width - 1)
        if room % 4 == 0:
            return room // 4 * 3, 'v' * width
    raise AssertionError('unreachable: four widths cover every remainder')


# ==== The rig: the real listener on its own loop, the real gateway and door ======


class _OrgResolver(TargetResolver):
    """Every org's target is the live database (one DSN for all of them)."""

    def __init__(self, dsn: str) -> None:
        super().__init__(environ={}, root=lambda: '.')
        self._dsn = dsn

    async def target_for(self, account: Any, scope: Any, *, create: bool = True) -> Target:
        org = scope.org_id
        return Target(key=f'e2e:{org}', kind='org', owner_id=org, org_id=org, dialect='postgresql', url=self._dsn)


class _Door:
    """
    The listener, serving on a loop of its own, and a node's ``NodeDatabase`` sending through the real gateway.

    ``replies`` records each operation's reply body as the listener pages it
    (``(row count, each row's bytes, whether it carried a page cursor)``), and
    ``pages`` each ``gw.page`` it answered; both are read through the
    service's own methods, which stay whatever class they come from.
    """

    def __init__(self, dsn: str) -> None:
        from ai.egress.client import NodeGateway, ProxyEndpoints
        from ai.egress.doors.database import DatabaseBackend
        from ai.egress.doors.service import DoorsService, _row_bytes
        from rocketlib.doors import NodeDatabase
        from rocketlib.gateway import _test_gateway, setNodeGateway

        engines = {'e1': FakeEngine()}
        engines['e1'].admit(BINDING, _control(), ALICE)
        self.loop = asyncio.new_event_loop()
        self.replies: List[Tuple[int, List[int], bool]] = []
        self.pages: List[Dict[str, Any]] = []
        ready = threading.Event()
        box: Dict[str, Any] = {}

        def run() -> None:
            asyncio.set_event_loop(self.loop)
            service = DoorsService(
                identity=FakeIdentity(),
                engine_of=engines.get,
                account=FakeAccount(limits={}),
                resolver=_OrgResolver(dsn),
                backends={'database': DatabaseBackend},
            )
            server = self.loop.run_until_complete(asyncio.start_server(service.serve, '127.0.0.1', 0))
            box.update(service=service, server=server, port=server.sockets[0].getsockname()[1])
            ready.set()
            self.loop.run_forever()

        self.thread = threading.Thread(target=run, name='doors-e2e', daemon=True)
        self.thread.start()
        assert ready.wait(30), 'the doors listener did not start'
        self.service, self._server = box['service'], box['server']

        # The spies: instance attributes over the service's own methods, so a test's patch of the class still runs
        paged, page = self.service._paged, self.service._page

        def spy_paged(handle: Any, body: Any) -> Any:
            out = paged(handle, body)
            rows = body.get('rows') if isinstance(body, dict) else None
            if isinstance(rows, list) and rows:
                self.replies.append(
                    (len(rows), [_row_bytes(r) for r in rows], isinstance(out, dict) and 'cursor' in out)
                )
            return out

        async def spy_page(engine: Any, arguments: Dict[str, Any], *rest: Any) -> Dict[str, Any]:
            answer = await page(engine, arguments, *rest)
            self.pages.append({'rows': len(answer.get('rows') or []), 'cursor': 'cursor' in answer})
            return answer

        self.service._paged, self.service._page = spy_paged, spy_page

        # The engine's one call installs it; the close takes it out through the tests' way in (R389)
        self._unset_gateway = _test_gateway
        self.gateway = NodeGateway(ProxyEndpoints('spawn', '127.0.0.1', {'doors': box['port']}, 'token-1'))
        setNodeGateway(self.gateway)
        self.db = NodeDatabase(BINDING)

    def reset(self) -> None:
        """Forget the recorded replies and pages."""
        self.replies.clear()
        self.pages.clear()

    def unread_pages(self) -> int:
        """The bytes of pages the listener still holds, across every handle; 0 when no cursor is left behind."""
        held = [handle for handle in list(self.service._handles.values()) if handle.pages is not None]
        assert not held, f'{len(held)} handle(s) still hold a page cursor'
        return self.service.parked_bytes()

    def close(self) -> None:
        """Close the door, the gateway's connection and the listener."""
        self.db.close()
        self._unset_gateway(None, unset=True)
        link = self.gateway._doors
        if link is not None and link._connection is not None:
            link._connection.drop('the test ended')
        asyncio.run_coroutine_threadsafe(self.service.aclose(), self.loop).result(60)
        self._server.close()
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(30)


@pytest.fixture(scope='module')
def door() -> Iterator[_Door]:
    """The listener on the live database and a node's door through the real gateway, for the module."""
    rig = _Door(PG_DSN or '')
    try:
        yield rig
    finally:
        rig.close()


@pytest.fixture
def fresh(door: _Door) -> _Door:
    """
    The rig with its records cleared, and nothing left over from the last cell.

    A cell that failed may leave a cursor on the handle; the door is closed then (its next operation opens a new
    handle), so each cell stands on its own and one failure never fails the cells after it.
    """
    door.reset()
    # The suite's conftest starts every test with no gateway installed (R389, _reset_egress_gateway): the
    # module's rig puts its own back through the tests' way in, so each cell reaches the listener
    door._unset_gateway(door.gateway)
    if any(handle.pages is not None for handle in list(door.service._handles.values())):
        door.db.close()
    return door


# ==== The operations, as a node calls them =======================================


def _run(door: _Door, operation: str, sql: str, max_rows: int = 1) -> List[Dict[str, Any]]:
    """One operation's rows as the node gets them; a cursor read to its end."""
    db = door.db
    if operation == 'read':
        return db.read(sql, max_rows=max_rows, timeout=300)['rows']
    if operation == 'execute':
        return db.execute(sql, max_rows=max_rows, timeout=300)['rows']
    with db.cursor(sql, timeout=300) as pages:
        return [row for page in pages for row in page]


def _check_digest(door: _Door, kind: str, n: int, value: Any) -> None:
    """The database's own md5 and length of the value it generated, against the value the node got."""
    row = door.db.read(_digest_sql(kind, n), timeout=300)['rows'][0]
    assert (row['md5'], row['length']) == _digest(kind, value)


# ==== The matrix: one large row ==================================================


def _cells() -> List[Any]:
    cells = []
    for operation in OPERATIONS:
        for kind in TYPES:
            for size in ROW_SIZES:
                cells.append(pytest.param(operation, kind, size, id=f'{operation}-{kind}-{size}'))
    return cells


@pytest.mark.parametrize('operation,kind,size', _cells())
def test_one_row_round_trips_exactly_through_the_real_client_and_listener(fresh, operation, kind, size):
    """One row of each type, on each side of PAGE_BYTES and past it, comes back byte for byte with no cursor left."""
    door = fresh
    row_bytes = ROW_SIZES[size]
    n, column = _shape(kind, row_bytes)
    started = time.perf_counter()

    rows = _run(door, operation, f'SELECT {_value_sql(kind, n)} AS {column}')

    # The row the listener paged was the size the cell names, exactly (a cursor's open answers no rows, so the
    # first reply with rows is the operation's own), and nothing is left behind it
    count, sizes, cursor = door.replies[0]
    assert (count, sizes) == (1, [row_bytes]), f'the listener counted {sizes}, not [{row_bytes}]'
    assert door.unread_pages() == 0
    followed = len(door.pages)

    # The value, exactly, and the database's own digest of it
    assert len(rows) == 1 and list(rows[0]) == [column]
    value = rows[0][column]
    expected = _expected(kind, n)
    assert type(value) is type(expected)
    assert value == expected, f'{operation} {kind} {size}: the value differs from the one generated in SQL'
    _check_digest(door, kind, n, value)
    print(
        f'\n{operation:8} {kind:6} {size:7} value {n:>9} row {row_bytes:>9} '
        f'cursor {"yes" if cursor else "no":3} gw.page {followed} {time.perf_counter() - started:.2f}s'
    )


# ==== The matrix: many small rows across pages ===================================


@pytest.mark.parametrize('operation', OPERATIONS)
@pytest.mark.parametrize('kind', TYPES)
def test_many_small_rows_cross_page_boundaries_and_round_trip_in_order(fresh, operation, kind):
    """3,000 rows of 1 KiB, over three pages, come back whole, in order, each exactly; no cursor left."""
    door = fresh
    started = time.perf_counter()
    sql = f'SELECT i, {_value_sql(kind, MANY_VALUE)} AS v FROM generate_series(1, {MANY_ROWS}) AS i ORDER BY i'

    rows = _run(door, operation, sql, max_rows=MANY_ROWS)

    expected = _expected(kind, MANY_VALUE)
    assert [row['i'] for row in rows] == list(range(1, MANY_ROWS + 1))
    assert all(row['v'] == expected for row in rows)

    # The result crossed pages: its first reply carried a cursor, the reader followed it to a page with none
    assert any(cursor for *_, cursor in door.replies), 'the result never crossed a page'
    assert len(door.pages) >= 2 and door.pages[-1]['cursor'] is False
    assert door.unread_pages() == 0
    print(
        f'\n{operation:8} {kind:6} {MANY_ROWS} x {MANY_VALUE} B: gw.page {len(door.pages)} '
        f'{time.perf_counter() - started:.2f}s'
    )


# ==== The matrix: 50 MB ==========================================================


@pytest.mark.slow
@pytest.mark.parametrize('operation', OPERATIONS)
@pytest.mark.parametrize('kind', TYPES)
def test_a_50_mb_value_round_trips_or_is_refused_in_words(fresh, operation, kind):
    """
    A 50 MB text or json value comes back whole; a 50 MB bytea, over the 64 MiB cap as hex, is refused in words.

    Marked ``slow``; the module's cells run one at a time, so one 50 MB value is in memory at once.
    """
    from rocketlib.doors import DoorError, DoorQueryError

    door = fresh
    started = time.perf_counter()
    sql = f'SELECT {_value_sql(kind, BIG_VALUE)} AS v'

    if kind == 'bytea':
        with pytest.raises(DoorError) as refused:
            _run(door, operation, sql)
        words = str(refused.value)
        assert isinstance(refused.value, DoorQueryError) and refused.value.kind == 'overflow', repr(refused.value)
        assert '64 MiB' in words, words
        outcome = f'refused: {words[:90]}'
    else:
        rows = _run(door, operation, sql)
        assert len(rows) == 1
        value = rows[0]['v']
        assert value == _expected(kind, BIG_VALUE), f'{operation} {kind}: the 50 MB value differs'
        _check_digest(door, kind, BIG_VALUE, value)
        del rows, value
        outcome = 'round-tripped'

    assert door.unread_pages() == 0
    print(f'\n{operation:8} {kind:6} 50 MB: {outcome} {time.perf_counter() - started:.2f}s')


# ==== A cursor's fetch the byte pool cannot take =================================

#: How the memory refusal of a cursor's fetch starts, when the server's pool held it: never the cursor-failure
#: words.
_MEMORY_WORDS = (
    "The server is short of memory for database door results, so this cursor's next rows could not be taken within "
    'RR_DOORS_POOL_WAIT seconds. This is temporary: open the cursor again'
)

#: How it starts when the pipeline's owner held its share of the pool (``memory`` rule 8), whatever the pool has free.
_OWNER_WORDS = (
    "This pipeline's share of the server's memory for database door results is in use, so this cursor's next rows "
    'could not be taken within RR_DOORS_POOL_WAIT seconds. This is temporary: open the cursor again'
)


def test_a_cursor_fetch_the_pool_cannot_take_is_refused_in_memory_words_and_a_reopen_reads_every_row(
    fresh, monkeypatch
):
    """
    A fetch the byte pool cannot take within its wait is refused in the memory words, as is a fetch after it; reopened
    once the pool is free, the cursor reads every row from the first, byte for byte.

    The pool is the process's own (``memory.MEMORY``: the gate's and the listener's), its wait shortened to the
    least ``RR_DOORS_POOL_WAIT`` takes, and held full by reservations of other orgs between two fetches. The node
    sees a ``DoorMemoryError`` (class ``memory``), a ``DoorQueryError`` of kind ``cursor_gone``, in the pool's words.
    """
    from ai.egress.doors.database import _memory_words
    from ai.egress.doors.memory import MEMORY, POOL_WAIT_RANGE_SECONDS, Holder
    from rocketlib.doors import DoorMemoryError, DoorQueryError

    door = fresh
    db = door.db
    count, width = 6, MIB
    sql = f'SELECT i, repeat(chr(64 + i), {width}) AS v FROM generate_series(1, {count}) AS i ORDER BY i'
    expected = [{'i': i, 'v': chr(64 + i) * width} for i in range(1, count + 1)]
    monkeypatch.setattr(MEMORY, 'pool_wait', POOL_WAIT_RANGE_SECONDS[0])
    hogs: List[Any] = []
    try:
        # Step 1: the cursor opens and its first page comes while the pool is free
        pages = db.cursor(sql, page_rows=1, timeout=60)
        assert next(pages) == expected[:1]

        # Step 2: the pool held full by other orgs, each within its cap
        while MEMORY.capacity - MEMORY.used > 0:
            hog = Holder(f'e2e-hog-{len(hogs)}', person=f'e2e-hog-{len(hogs)}', owner=f'e2e-hog-{len(hogs)}')
            assert MEMORY.try_reserve(hog, min(MEMORY.cap, MEMORY.capacity - MEMORY.used))
            hogs.append(hog)
            assert len(hogs) < 64, 'the pool never filled'

        # Step 3: the next fetch waits out the pool's wait and is refused in the memory words, never a failure's
        started = time.perf_counter()
        with pytest.raises(DoorQueryError) as starved:
            next(pages)
        waited = time.perf_counter() - started
        words = str(starved.value)
        assert isinstance(starved.value, DoorMemoryError), repr(starved.value)
        assert starved.value.kind == 'cursor_gone', repr(starved.value)
        assert words.startswith(_MEMORY_WORDS) and words == _memory_words('cursor'), words
        assert 'failed while reading' not in words

        # Step 4: a fetch after it, as the node's cursor sends one, is told the same, as the same class
        with pytest.raises(DoorQueryError) as late:
            db._cursor_request('cursor_fetch', pages._handle, cursorId=pages._id, maxRows=1)
        assert isinstance(late.value, DoorMemoryError), repr(late.value)
        assert late.value.kind == 'cursor_gone' and str(late.value) == words
        assert 'failed while reading' not in str(late.value)
    finally:
        for hog in hogs:
            MEMORY.end(hog)

    # Step 5: the pool free again, the cursor reopened reads every row from the first, byte for byte
    with db.cursor(sql, page_rows=2, timeout=60) as again:
        rows = [row for page in again for row in page]
    assert rows == expected
    assert door.unread_pages() == 0
    print(f'\nmemory cursor: refused after {waited:.2f}s with the memory words; reopened, {len(rows)} rows exact')


def test_a_cursor_fetch_the_pipelines_share_cannot_take_names_the_pipeline_though_the_pool_is_empty(fresh, monkeypatch):
    """
    The pool all but empty, the pipeline's owner at its cap (another org's caller of the same pipeline holds it): the
    fetch is refused as a memory refusal naming this pipeline's share, never "the server is short of memory".

    Twelve orgs calling one pipeline once got the server's words with the pool 23% used (``memory`` rule 8). The
    rig's binding is alice's control (``test_service._control``): its owner is ``door_owner`` of it.
    """
    from ai.egress.doors.database import _memory_words
    from ai.egress.doors.memory import LIMIT_OWNER, MEMORY, POOL_WAIT_RANGE_SECONDS, Holder
    from ai.egress.doors.service import door_owner
    from rocketlib.doors import DoorMemoryError, DoorQueryError

    door = fresh
    db = door.db
    count, width = 4, MIB
    sql = f'SELECT i, repeat(chr(64 + i), {width}) AS v FROM generate_series(1, {count}) AS i ORDER BY i'
    expected = [{'i': i, 'v': chr(64 + i) * width} for i in range(1, count + 1)]
    owner = door_owner(_control())
    monkeypatch.setattr(MEMORY, 'pool_wait', POOL_WAIT_RANGE_SECONDS[0])
    other = Holder('e2e-owner-other-org', person='e2e-owner-other-person', owner=owner)
    try:
        # Step 1: the cursor opens and its first page comes while nothing else is held
        pages = db.cursor(sql, page_rows=1, timeout=60)
        assert next(pages) == expected[:1]

        # Step 2: another org's caller of the same pipeline holds the rest of the owner's cap; the pool is empty
        # but for it
        assert MEMORY.try_reserve(other, MEMORY.cap - MEMORY.held(owner=owner))
        assert MEMORY.held(owner=owner) == MEMORY.cap
        assert MEMORY.used <= MEMORY.cap < MEMORY.capacity, 'the pool is more than one share full'

        # Step 3: the next fetch is refused for the pipeline's share, a DoorMemoryError of kind cursor_gone
        with pytest.raises(DoorQueryError) as held:
            next(pages)
        words = str(held.value)
        assert isinstance(held.value, DoorMemoryError) and held.value.kind == 'cursor_gone', repr(held.value)
        assert words.startswith(_OWNER_WORDS) and words == _memory_words('cursor', LIMIT_OWNER), words
        assert 'The server is short of memory' not in words
        assert not any(ch.isdigit() for ch in words) and 'e2e-owner-other' not in words
    finally:
        MEMORY.end(other)

    # Step 4: the mutation pair: the owner's share free again, the cursor reopened reads every row
    with db.cursor(sql, page_rows=2, timeout=60) as again:
        rows = [row for page in again for row in page]
    assert rows == expected
    assert door.unread_pages() == 0
