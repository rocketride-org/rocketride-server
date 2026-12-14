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
What a large row's shaping holds against what the byte pool counts, with no database.

A chunked row is joined through the door's own reader (``_Parts``) from
base64 parts, as the chunk guard sends them, and shaped through
``_Rows.encode`` and ``_as_row``: tracemalloc's peak over all of it (every
short peak, which RSS sampling misses) never passes the row's charge, its
first part's reservation and every top-up shaping made. Each value shape:
ASCII, ASCII and one emoji, all newlines, all U+0001, U+0001 and
one emoji, a long non-BMP run; as text, json and jsonb, and in rows of more
than one column.

The text and json shapers that write from bytes are checked against json's
own output, byte for byte (``json.dumps(ensure_ascii=False)``, and the str
shaper ``_json_json`` they replace).
"""

from __future__ import annotations

import binascii
import json
import random
import time
import tracemalloc
from types import SimpleNamespace
from typing import Any, Callable, List, Optional, Tuple

import pytest

from ai.egress.doors import database as db
from ai.egress.doors.backend import MAX_RESULT_BYTES, MAX_TIMEOUT, KIND_BUSY, KIND_TIMEOUT, DoorMemoryFailure
from ai.egress.doors.charge import CHARGE_JSON, Charge, row_charge
from ai.egress.doors.memory import DoorMemory, Holder

MIB = 1 << 20

#: Each value shape, about ``size`` UTF-8 bytes.
_SHAPES: List[Tuple[str, Callable[[int], str]]] = [
    ('ascii', lambda size: 'k' * size),
    ('ascii_emoji', lambda size: 'k' * (size - 4) + '\U0001f600'),
    ('newlines', lambda size: '\n' * size),
    ('u0001', lambda size: '\x01' * size),
    ('u0001_emoji', lambda size: '\x01' * (size - 4) + '\U0001f600'),
    ('non_bmp', lambda size: '\U0001f600' * (size // 4)),
]

#: The part size the chunk guard sends (base64 of 24 KiB).
_PART = 24 * 1024


def _wire(family: str, value: Any) -> bytes:
    """A column's text as the guard sends it: a bytea's hex, any other value's UTF-8."""
    if family == 'bytea':
        return b'\\x' + bytes(value).hex().encode('ascii')
    return value.encode('utf-8')


def _reader(families: List[str], grown: List[int]) -> Any:
    """A chunked reader of these column families, its row hook counting what shaping reserves."""
    reader = db._Rows.__new__(db._Rows)
    reader._plans = [db._Plan(family, None) for family in families]
    reader._cursor = None
    reader._names = [f'c{index}' for index in range(len(families))]
    reader._parts = db._Parts()
    reader.on_row = lambda size: grown.append(size)
    return reader


def _shape_row(columns: List[Tuple[str, Any]]) -> Tuple[int, int, bytes]:
    """
    One chunked row joined from its parts and shaped, under tracemalloc.

    Returns:
        The peak bytes held while it was joined and shaped (beyond what was held before its first part), the
        row's charge (first part and top-ups), and the row's reply bytes.
    """
    texts = [_wire(family, value) for family, value in columns]
    lengths = [len(text) for text in texts]
    joined = b''.join(texts)
    del texts
    parts = [
        binascii.b2a_base64(joined[start : start + _PART], newline=False).decode('ascii')
        for start in range(0, len(joined), _PART)
    ]
    del joined
    families = [family for family, _ in columns]
    grown: List[int] = []
    reader = _reader(families, grown)
    raw = {index for index, family in enumerate(families) if family == 'bytea'}
    utf8 = {index for index, family in enumerate(families) if family in db._BYTES_FAMILIES}
    charge = row_charge(zip(families, lengths))
    count = len(parts)
    texts_out: Any = None
    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        tracemalloc.reset_peak()
        for index in range(count):
            part = parts[index]
            parts[index] = None
            texts_out = reader._parts.add(
                index + 1, count, '{' + ','.join(map(str, lengths)) + '}', part, raw=raw or None, utf8=utf8 or None
            )
            part = None
        row = db._Charged(texts_out)
        row.charge = charge
        texts_out = None
        shaped = reader.encode(row, MAX_RESULT_BYTES)
        assert shaped is not None
        values, size = shaped
        shaped = None
        written, _ = db._as_row(values, size, reader._names, 0, 'list')
        values = None
        peak = tracemalloc.get_traced_memory()[1] - before
    finally:
        tracemalloc.stop()
    assert row.charge == charge + sum(grown)
    return peak, row.charge, bytes(written)


# ==== The peak never passes the charge ===========================================


@pytest.mark.parametrize('family', ['text', 'json', 'jsonb'])
@pytest.mark.parametrize('shape', [name for name, _ in _SHAPES])
def test_a_large_values_shaping_never_holds_more_than_its_row_is_charged(family, shape):
    # Failing first: the factors held for ASCII with nothing to escape only; one emoji made the text's str and its JSON
    # str four bytes a character (8x the wire against 2.0), U+0001 six bytes escaped (12x), both 30x
    make = dict(_SHAPES)[shape]
    value = make(MIB)
    if family != 'text':
        value = json.dumps({'a': value}, ensure_ascii=False)
    peak, charged, written = _shape_row([(family, value)])
    wire = len(value.encode('utf-8'))
    print(f'\n[{family} {shape}] wire {wire} peak {peak / wire:.2f}x charged {charged / wire:.2f}x')
    assert peak <= charged, f'{family} {shape}: held {peak} against {charged} charged ({peak / wire:.2f}x the wire)'
    # The reply is the value's own JSON
    want = json.dumps([value if family == 'text' else json.loads(value)], ensure_ascii=False, separators=(',', ':'))
    assert written == want.encode('utf-8')


@pytest.mark.parametrize('shape', [name for name, _ in _SHAPES])
def test_a_row_of_a_large_text_and_a_tiny_bytea_holds_no_more_than_its_charge(shape):
    # Failing first: the bytea's memoryview kept the row's one buffer alive while the text was shaped: 3.0x against 2.0x
    value = dict(_SHAPES)[shape](MIB)
    peak, charged, written = _shape_row([('text', value), ('bytea', b'\x01\x02\x03')])
    wire = len(value.encode('utf-8'))
    print(f'\n[text+bytea {shape}] peak {peak / wire:.2f}x charged {charged / wire:.2f}x')
    assert peak <= charged
    assert written == json.dumps([value, {'$bytes': 'AQID'}], ensure_ascii=False, separators=(',', ':')).encode()


def test_a_row_of_two_large_byteas_holds_no_more_than_its_charge():
    # Failing first: buffer, base64 and its join at once: 1.67x against 1.5x
    peak, charged, _ = _shape_row([('bytea', b'k' * (MIB // 2)), ('bytea', b'q' * (MIB // 2))])
    assert peak <= charged


def test_a_row_of_an_escaped_text_and_an_emoji_json_holds_no_more_than_its_charge():
    peak, charged, _ = _shape_row([('text', '\x01' * MIB), ('json', json.dumps(['\U0001f600' * 500] * 200))])
    assert peak <= charged


# ==== A column read as a str is charged at its widest before the str is made ======


def _array_reader(on_row: Callable[[int], None]) -> Any:
    """A chunked reader of one text[] column (read as a str: no shaper from its bytes), as the cursor reads it."""
    reader = db._Rows.__new__(db._Rows)
    reader._plans = [db._Plan('array', None, db._Plan('text', None))]
    reader._cursor = None
    reader._names = ['c0']
    reader._mode = db._CHUNKED
    reader._strip = db._GUARD_WIDTH[db._CHUNKED]
    reader._parts = db._Parts()
    reader.sizes = db._Sizes(1)
    reader._raw = set()
    reader._utf8 = set()
    reader.on_row = on_row
    return reader


def _shape_array_row(text: str) -> Tuple[int, int, List[Tuple[int, int]], bytes]:
    """
    One chunked text[] row read through the reader's own ``_read`` from its parts and shaped, under tracemalloc.

    Returns:
        The peak held while it was joined and shaped (beyond what was held before its first part), the row's
        charge (its first part and every top-up), each reservation with what was held when it was asked, and the
        row's reply bytes.
    """
    wire = text.encode('utf-8')
    length = len(wire)
    parts = [
        binascii.b2a_base64(wire[start : start + _PART], newline=False).decode('ascii')
        for start in range(0, length, _PART)
    ]
    del wire
    count = len(parts)
    moments: List[Tuple[int, int]] = []
    row: Any = None
    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        tracemalloc.reset_peak()

        def on_row(size: int) -> None:
            moments.append((size, tracemalloc.get_traced_memory()[0] - before))

        reader = _array_reader(on_row)
        for index in range(count):
            part = parts[index]
            parts[index] = None
            # The node's column (NULL on a part), then the guard's: flag, part, parts, lengths, part's bytes, size
            read = reader._read((None, 'f', str(index + 1), str(count), '{%d}' % length, part, None))
            part = None
            if read is not db._PARTIAL:
                row = read
        assert row.__class__ is db._Charged
        shaped = reader.encode(row, MAX_RESULT_BYTES)
        assert shaped is not None
        values, size = shaped
        shaped = None
        written, _ = db._as_row(values, size, reader._names, 0, 'list')
        values = None
        peak = tracemalloc.get_traced_memory()[1] - before
    finally:
        tracemalloc.stop()
    assert row.charge == sum(size for size, _ in moments)
    return peak, row.charge, moments, bytes(written)


def test_a_non_ascii_array_is_charged_at_its_widest_before_its_str_is_made():
    # Failing first: an array is read as a str, charged CHARGE_JSON (3.0) at its first part; one character past
    # U+FFFF made CPython hold that str at four bytes a character, and the JSON written from it as wide, while only
    # three times its bytes were counted
    element = 'k' * (MIB - 8) + '\U0001f600'
    peak, charged, moments, written = _shape_array_row('{"' + element + '"}')
    length = len(element.encode('utf-8')) + 4
    print(f'\n[text[] emoji] wire {length} peak {peak / length:.2f}x charged {charged / length:.2f}x')
    assert peak <= charged, f'held {peak} against {charged} charged ({peak / length:.2f}x the wire)'
    # The top-up came after the first part's charge and before the str: then only the column's buffer was held
    assert len(moments) == 2 and moments[0][0] == row_charge([('array', length)])
    assert moments[1][1] < length + 256 * 1024
    assert written == json.dumps([[element]], ensure_ascii=False, separators=(',', ':')).encode('utf-8')


def test_an_ascii_array_keeps_its_charge_with_no_top_up():
    # The mutation pair: nothing past ASCII, nothing reserved past the first part's CHARGE_JSON
    element = 'k' * (MIB - 4)
    _, charged, moments, written = _shape_array_row('{"' + element + '"}')
    assert len(moments) == 1 and charged == row_charge([('array', MIB)])
    assert written == json.dumps([[element]], ensure_ascii=False, separators=(',', ':')).encode('utf-8')


def test_a_non_ascii_array_the_pool_cannot_top_up_is_refused_before_its_str_is_made():
    calls: List[int] = []

    def on_row(size: int) -> None:
        calls.append(size)
        if len(calls) > 1:
            raise DoorMemoryFailure(KIND_BUSY, 'the pool is full')

    reader = _array_reader(on_row)
    text = '{"' + 'k' * (_PART * 2) + '\U0001f600"}'
    wire = text.encode('utf-8')
    parts = [
        binascii.b2a_base64(wire[start : start + _PART], newline=False).decode('ascii')
        for start in range(0, len(wire), _PART)
    ]
    made: List[Any] = []
    real = db._Rows._from_texts
    reader._from_texts = lambda texts: made.append(texts) or real(reader, texts)
    with pytest.raises(DoorMemoryFailure):
        for index, part in enumerate(parts):
            reader._read((None, 'f', str(index + 1), str(len(parts)), '{%d}' % len(wire), part, None))
    # Refused at the join, after the first part's charge, with no str of the column made
    assert len(calls) == 2 and made == []


# ==== The text shaper from bytes is json's own, byte for byte ====================


def _random_texts() -> List[str]:
    rnd = random.Random(327)
    alphabet = [chr(code) for code in range(0x80)] + ['é', 'Ā', '€', ' ', '\U0001f600', '\U0010ffff']
    texts = [''.join(rnd.choice(alphabet) for _ in range(rnd.randrange(0, 20000))) for _ in range(200)]
    texts += ['', '"', '\\', ''.join(chr(code) for code in range(0x20)) + '"\\', '\x7f', '\U0001f600' * 9000]
    return texts


def test_the_text_shaper_writes_jsons_own_bytes_for_every_text():
    for text in _random_texts():
        raw = text.encode('utf-8')
        want = json.dumps(text, ensure_ascii=False).encode('utf-8')
        assert db._escape_growth(raw) == len(want) - 2 - len(raw)
        written = db._text_json_owned([bytearray(raw)], 1 << 30)
        assert bytes(written) == want, text[:40]


def test_the_text_shaper_counts_what_escaping_adds_before_it_writes_and_stops_at_its_room():
    raw = ('a\x01"\n' * 1000).encode()
    grown: List[int] = []
    written = db._text_json_owned([bytearray(raw)], 1 << 30, grown.append)
    assert grown == [2 * (5 + 1 + 1) * 1000] and len(written) == len(raw) + 2 + 7000
    # One byte short of its exact size: refused, nothing reserved
    grown.clear()
    assert db._text_json_owned([bytearray(raw)], len(raw) + 2 + 7000 - 1, grown.append) is None and grown == []


@pytest.mark.parametrize(
    'bad', [b'\xff', b'\xc3', b'ok\xe2\x82', b'\xed\xa0\x80', b'\xf4\x90\x80\x80', b'\xc0\xaf'], ids=repr
)
def test_a_text_that_is_not_utf8_is_refused_as_a_broken_row_as_before(bad):
    # An SQL_ASCII database may hold any bytes: a str of them refused it, and the bytes path refuses it alike
    # (surrogates encoded, overlong forms, past U+10FFFF, cut short)
    value = b'k' * 70000 + bad
    parts = db._Parts()
    chunk = binascii.b2a_base64(value, newline=False).decode('ascii')
    with pytest.raises(db._PartsBroken):
        parts.add(1, 1, '{' + str(len(value)) + '}', chunk, utf8={0})
    with pytest.raises(UnicodeDecodeError):
        str(value, 'utf-8')


# ==== The json shaper from bytes is the str shaper's, byte for byte ===========


def _json_corpus() -> List[str]:
    deep = '[' * 300 + '1' + ']' * 300
    texts = [
        '{}',
        '[]',
        '""',
        '0',
        '-0',
        '[-0, 0.0, -0.0, 1e15, 1E2, 1e-7, 1.5e300, 1e400, -1e400, 12345678901234567.5, 0.1, 9007199254740993]',
        '[' + ', '.join(['1e15'] * 50) + ']',
        '{"$bytes": "AQID"}',
        '{"$object": 1}',
        '{"$ts": 1, "$ts": 2}',
        '{"$ts": 1, "x": 2}',
        '[{"$decimal": "1.5"}, {"a": {"$date": "2020-01-01"}}]',
        '{"a": 1, "a": 2, "b": [true, false, null]}',
        '{"k": "\\" \\\\ \\b \\f \\n \\r \\t"}',
        '"' + ''.join('\\u%04x' % code for code in range(0x20) if chr(code) not in '\b\f\n\r\t') + '"',
        '"\\u001F \\u000A \\u0008"',
        '"\\/ path\\/to"',
        '"\\u00e9t\\u00E9 \\u20ac"',
        '"\\ud83d\\ude00 \\uD83D\\uDE00"',
        '{"\\u0024ts": 5}',
        '"\U0001f600 raw é   \U0010ffff"',
        '{"\U0001f600": ["\U0001f600", {"é": "\\n"}]}',
        '  {\n  "a" : [ 1 ,\t2 ] ,\r\n "b" : { } }  ',
        deep,
        '{"a": ' * 200 + '1' + '}' * 200,
        json.dumps({'k': '\x01' * 100 + '\U0001f600'}, ensure_ascii=False),
        json.dumps({'k': '\x01' * 100 + '\U0001f600'}, ensure_ascii=True),
        json.dumps([{'$ts': index} for index in range(100)]),
        '{"a": 1',
        '[1, 2',
        '{"a": 1}}',
        'nul',
    ]
    return texts


def test_the_json_shaper_from_bytes_writes_the_str_shapers_bytes_for_every_text():
    canonical = fallback = refused = 0
    for text in _json_corpus():
        for unique in (False, True):
            raw = text.encode('utf-8')
            try:
                want: Optional[bytes] = db._json_json(text, 1 << 30, unique).encode('utf-8')
            except db._Exact:
                want = None
            if db._JSON_CANONICAL.fullmatch(raw) is not None:
                canonical += 1
                try:
                    got: Optional[bytes] = db._json_json_bytes(bytearray(raw), 1 << 30)
                except db._Exact:
                    got = None
                assert got == want, text[:60]
            cell: List[Any] = [bytearray(raw)]
            try:
                written = db._json_json_owned(cell, 1 << 30, unique)
                got = written if written.__class__ is bytes else written.encode('utf-8')
            except db._Exact:
                got = None
                # The text is handed back for the caster
                assert len(cell) == 1
            if want is None:
                refused += 1
            elif db._JSON_CANONICAL.fullmatch(raw) is None:
                fallback += 1
            assert got == want, text[:60]
    assert canonical and fallback and refused


def test_the_json_shaper_from_bytes_stops_at_its_room_as_the_str_shaper_does():
    text = json.dumps(['x' * 100] * 100, separators=(',', ':'))
    for room in (0, 1, 50, 5000, len(text) - 1):
        assert db._json_json_bytes(bytearray(text.encode()), room) is None
        assert db._json_json(text, room, False) is None


def test_what_a_json_grows_past_its_text_is_reserved_as_it_is_written():
    text = '[' + ','.join(['1e15'] * 40000) + ']'
    grown: List[int] = []
    written = db._json_json_bytes(bytearray(text.encode()), 1 << 30, grown.append)
    assert sum(grown) >= 2 * (len(written) - len(text))
    assert written == db._json_json(text, 1 << 30, False).encode()


# ==== A fallback's charge comes before its str =================================


@pytest.mark.parametrize(
    'trigger',
    [
        ('e_acute', '"' + '\\u00e9' * (MIB // 6) + '"'),
        ('solidus', '"' + 'a\\/' * (MIB // 3) + '"'),
        ('surrogates', '"' + '\\ud83d\\ude00' * (MIB // 12) + '"'),
    ],
    ids=lambda trigger: trigger[0],
)
def test_a_json_text_with_another_escape_is_charged_before_its_str_is_built(trigger):
    # A json text whose escapes json writes otherwise is read as a str, as before; its cost is
    # classified from its bytes and reserved first. The reservation's moment, against what was allocated by then
    _, text = trigger
    raw = bytearray(text.encode('utf-8'))
    assert db._JSON_CANONICAL.fullmatch(raw) is None
    moments: List[Tuple[int, int]] = []
    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        tracemalloc.reset_peak()

        def grow(size: int) -> None:
            current, peak = tracemalloc.get_traced_memory()
            moments.append((size, peak - before))

        cell: List[Any] = [raw]
        raw = None
        written = db._json_json_owned(cell, 1 << 30, False, grow)
        peak = tracemalloc.get_traced_memory()[1] - before
    finally:
        tracemalloc.stop()
    assert moments, 'nothing was reserved for the str'
    first_size, held_then = moments[0]
    length = len(text.encode('utf-8'))
    # At the reservation nothing of the value's size was allocated yet (the classification's slices only) ...
    assert held_then < 256 * 1024, held_then
    # ... while the str and its JSON came after it, and the reservation covers them
    assert peak >= length // 2
    assert first_size + int(CHARGE_JSON * length) >= peak
    assert written == db._json_json(text, 1 << 30, False)


# ==== The cap is checked before the copy =======================================


def test_a_text_whose_json_passes_the_cap_is_refused_before_a_byte_of_it_is_written():
    # Failing first: the escaped str was built whole, and only then measured against the cap. 11 MiB of U+0001 is 66 MiB
    # escaped, past the 64 MiB a reply may carry
    count = MAX_RESULT_BYTES // 6 + 1024
    grown: List[int] = []
    reader = _reader(['text'], grown)
    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        tracemalloc.reset_peak()
        row = db._Charged([bytearray(b'\x01') * count])
        row.charge = 0
        started = time.monotonic()
        assert reader.encode(row, MAX_RESULT_BYTES) is None
        elapsed = time.monotonic() - started
        peak = tracemalloc.get_traced_memory()[1] - before
    finally:
        tracemalloc.stop()
    print(f'\nrefused: wire {count} peak {peak} ({peak / count:.2f}x the wire) in {elapsed:.2f} s')
    # Its own buffer and the scan's slices: near its wire size, never near its escaped size (six times it)
    assert peak < count + 256 * 1024
    assert grown == []


# ==== A reply is never handed over with less counted than it keeps ==============


class _Gate:
    """A connection's gate over a real pool: reserve (at once, as within a short budget), hand over, its limit."""

    def __init__(self, pool: DoorMemory, holder: Holder) -> None:
        self.pool, self.holder = pool, holder
        self.reserved: List[int] = []

    @property
    def held(self) -> int:
        return self.holder.held

    def reserve(self, size: int, deadline: Optional[float] = None) -> bool:
        self.reserved.append(size)
        return self.pool.try_reserve(self.holder, size)

    def hand_over(self, size: int) -> Optional[Charge]:
        moved = self.pool.hand_over(self.holder, size)
        holder = self.holder
        return Charge(self.pool, holder.party, holder.person, holder.owner, moved) if moved else None

    def memory_limit(self) -> str:
        return self.holder.limit or 'pool'


def _backend(gate: _Gate) -> Tuple[Any, Any]:
    backend = db.DatabaseBackend.__new__(db.DatabaseBackend)
    backend.dialect = 'postgresql'
    backend._init_operation_state()
    backend._deadline = None
    dbapi = SimpleNamespace()
    backend._gates[id(dbapi)] = gate
    return backend, dbapi


def test_a_reply_kept_larger_than_its_gate_reserved_is_topped_up_before_it_is_handed_over():
    # Failing first: small rows of U+0001 kept as JSON six times their wire, reserved at three: the hand-over clamped to
    # what the gate held, and the reply went to its write with about half its size counted
    pool = DoorMemory(1000, 1.0)
    holder = Holder('org', person='p', owner='o')
    assert pool.try_reserve(holder, 300)
    gate = _Gate(pool, holder)
    backend, dbapi = _backend(gate)
    assert backend._hand_reply(dbapi, 600) is True
    assert backend._reply_charge.size == 600 and pool.used == 600 and gate.reserved == [300]


def test_a_reply_whose_rest_the_pool_cannot_take_is_refused_in_memory_words_never_handed_over_short():
    pool = DoorMemory(1000, 1.0)
    holder = Holder('org', person='p', owner='o')
    assert pool.try_reserve(holder, 300) and pool.try_reserve(Holder('other'), 600)
    backend, dbapi = _backend(_Gate(pool, holder))
    with pytest.raises(DoorMemoryFailure) as refused:
        backend._hand_reply(dbapi, 600)
    assert refused.value.kind == KIND_BUSY and 'could not be held until it was sent' in str(refused.value)
    # A failure's own path is told False, and keeps none of the rows
    backend2, dbapi2 = _backend(_Gate(pool, Holder('org2')))
    assert backend2._hand_reply(dbapi2, 600, refuse=False) is False


def test_a_reply_whose_top_up_fails_beside_a_cursors_pending_rows_is_refused_before_a_byte_moves():
    # Failing first: the gate held enough for the reply alone (100 against 60), so the reply took its 60 and was
    # answered, and the cursor's pending rows stayed on the gate with 40 counted for the 80 they hold
    pool = DoorMemory(1000, 1.0)
    holder = Holder('org', person='p', owner='o')
    assert pool.try_reserve(holder, 100) and pool.try_reserve(Holder('other'), 900)
    gate = _Gate(pool, holder)
    backend, dbapi = _backend(gate)
    backend._pending_held = 80
    with pytest.raises(DoorMemoryFailure) as refused:
        backend._hand_reply(dbapi, 60)
    assert refused.value.error_class == 'memory' and refused.value.kind == KIND_BUSY
    assert gate.reserved == [40] and gate.held == 100 and backend._reply_charge is None
    # A failure's own path is told False, with nothing moved either
    assert backend._hand_reply(dbapi, 60, refuse=False) is False
    assert gate.held == 100 and backend._reply_charge is None


def test_a_reply_beside_a_cursors_pending_rows_is_handed_over_when_its_top_up_is_granted():
    # The mutation pair: room for the top-up, the reply takes its 60 and the pending rows keep their 80
    pool = DoorMemory(1000, 1.0)
    holder = Holder('org', person='p', owner='o')
    assert pool.try_reserve(holder, 100)
    gate = _Gate(pool, holder)
    backend, dbapi = _backend(gate)
    backend._pending_held = 80
    assert backend._hand_reply(dbapi, 60) is True
    assert gate.reserved == [40] and backend._reply_charge.size == 60 and gate.held == 80 and pool.used == 140


def test_a_reply_from_a_gate_that_ended_takes_its_rest_from_the_pool_at_once():
    pool = DoorMemory(1000, 1.0)
    holder = Holder('org', person='p', owner='o')
    assert pool.try_reserve(holder, 300)
    pool.end(holder, keep=True)
    backend, dbapi = _backend(_Gate(pool, holder))
    assert backend._hand_reply(dbapi, 500) is True
    assert backend._reply_charge.size == 500 and pool.used == 500 and pool.held('org') == 500


# ==== A timeout is the pool's only when the waits took half its time ============


def test_a_timeout_after_a_short_wait_keeps_its_own_words_and_after_a_long_one_is_the_pools():
    backend = db.DatabaseBackend.__new__(db.DatabaseBackend)
    backend.dialect = 'postgresql'
    backend._init_operation_state()
    backend._timeout = (10.0, MAX_TIMEOUT)
    timeout = db.DoorQueryFailure(KIND_TIMEOUT, db._timeout_words(10.0, MAX_TIMEOUT))
    backend._wait_budget.waited, backend._wait_budget.limit = 0.005, 'org'
    assert backend._waited(timeout) is timeout
    backend._wait_budget.waited = 4.9
    assert backend._waited(timeout) is timeout
    backend._wait_budget.waited = 5.0
    told = backend._waited(timeout)
    assert isinstance(told, DoorMemoryFailure) and told.kind == KIND_TIMEOUT
    assert "Your organization's share" in str(told)


# ==== A value too large for one reply is said so, never "try again" ====


@pytest.mark.parametrize('refusal', ['busy', 'timeout', 'aborted', 'unknown', 'passed', 'cursor'])
def test_a_refusal_for_a_value_larger_than_a_share_says_it_is_too_large_never_to_try_again(refusal):
    from ai.egress.doors.memory import LIMIT_OVERSIZE

    words = db._memory_words(refusal, LIMIT_OVERSIZE)
    assert words.startswith('One value of this result is too large for the server to hold for database door results')
    assert 'Try again' not in words and 'try again' not in words
    failure = db._memory_failure(refusal, LIMIT_OVERSIZE)
    assert isinstance(failure, DoorMemoryFailure) and failure.kind == db._MEMORY_REFUSALS[refusal][0]
    # The mutation pair: the pool's own words still say to try again where they did
    if refusal == 'busy':
        assert db._memory_words(refusal, 'pool').endswith('Try again.')
