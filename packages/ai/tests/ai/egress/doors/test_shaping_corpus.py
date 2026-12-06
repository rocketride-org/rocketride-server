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
Tests for the database door's shaping from wire text (review M1, E-C9): byte for byte today's encoder.

Today (0fe6790045) a PostgreSQL value reached the node as psycopg2's caster
built it from the wire text, written by the wire's codec (``encode_value``)
and json (compact, ``ensure_ascii=False``). The door now writes each value's
JSON straight from its text (:class:`ai.egress.doors.database._Plan`). Every
case here holds the two to the same bytes, or both to a refusal, over a corpus
of wire texts for every type the door shapes: multi-dimensional arrays, NULL
and quoted elements, empty arrays, bounds, numeric's edge forms, json with
whitespace and duplicate keys, jsonb, timestamps with time zones and
infinity, hstore's escapes, uuid, bytea, ranges.

psycopg2's casters dereference the cursor they are given (its connection's
decoder, its tzinfo factory), so the reference runs on a real psycopg2
cursor: connected, with no database, to a scripted server on loopback that
answers the startup and nothing else (:func:`offline_cursor`). The live
variant (``RR_TEST_PG_DSN``) builds its corpus from the server's own output,
for every type pg_type names that the door has a caster for.
"""

from __future__ import annotations

import json
import os
import socket
import struct
import threading
import tracemalloc
from typing import Any, Dict, List, Optional, Tuple

import pytest

from ai.egress.doors import RawJSON, database
from ai.egress.doors.values import decode_value, encode_value

psycopg2 = pytest.importorskip('psycopg2')
extensions = pytest.importorskip('psycopg2.extensions')
extras = pytest.importorskip('psycopg2.extras')

# SQLAlchemy's psycopg2 dialect registers what the door's connections register globally (psycopg2.extras' ranges)
pytest.importorskip('sqlalchemy.dialects.postgresql.psycopg2')

#: The OIDs the scripted connection registers hstore and its array under, as SQLAlchemy does from the server's own.
HSTORE_OID, HSTORE_ARRAY_OID = 16385, 16390


# ==== A real psycopg2 cursor, offline ==========================================================


def _message(kind: bytes, body: bytes) -> bytes:
    """One backend message: its type, its length, its body."""
    return kind + struct.pack('!I', len(body) + 4) + body


def _serve_startup(listener: socket.socket) -> None:
    """Answer one libpq startup as a server would (no password asked), then read until the client goes."""
    sock, _ = listener.accept()
    try:
        length = struct.unpack('!I', sock.recv(4))[0]
        sock.recv(length - 4)
        reply = _message(b'R', struct.pack('!I', 0))
        for name, value in (
            ('client_encoding', 'UTF8'),
            ('server_encoding', 'UTF8'),
            ('server_version', '16.0'),
            ('standard_conforming_strings', 'on'),
            ('integer_datetimes', 'on'),
            ('DateStyle', 'ISO, MDY'),
            ('IntervalStyle', 'postgres'),
            ('TimeZone', 'UTC'),
        ):
            reply += _message(b'S', name.encode() + b'\0' + value.encode() + b'\0')
        reply += _message(b'K', struct.pack('!II', 1, 2)) + _message(b'Z', b'I')
        sock.sendall(reply)
        while sock.recv(65536):
            pass
    except OSError:
        pass
    finally:
        sock.close()


@pytest.fixture(scope='module')
def offline_cursor():
    """A psycopg2 cursor on a connection to a scripted server: the casters' real cursor, no database behind it."""
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    listener.listen(1)
    threading.Thread(target=_serve_startup, args=(listener,), daemon=True).start()
    conn = psycopg2.connect(
        host='127.0.0.1',
        port=listener.getsockname()[1],
        user='corpus',
        dbname='corpus',
        sslmode='disable',
        gssencmode='disable',
        connect_timeout=5,
    )
    # What SQLAlchemy registers on each door connection: uuid, and hstore where the extension is installed
    extras.register_uuid(conn_or_curs=conn)
    extras.register_hstore(conn, oid=HSTORE_OID, array_oid=HSTORE_ARRAY_OID)
    cursor = conn.cursor()
    try:
        yield cursor
    finally:
        cursor.close()
        conn.close()
        listener.close()


def _casters(cursor: Any) -> Dict[int, Any]:
    """The casters psycopg2 would use on the cursor's connection: its own before the global ones (as _Rows reads them)."""
    return {**database._pg_casters(), **database._connection_casters(cursor)}


def _today(oid: int, text: str, cursor: Any) -> Tuple[str, Optional[str]]:
    """
    Today's reply JSON for one wire text: psycopg2's caster, then the codec, then json (0fe6790045's path).

    Returns:
        ``('ok', json)``, or ``('refused', None)`` where the caster (or the codec) refused the text.
    """
    caster = _casters(cursor).get(oid)
    try:
        value = text if caster is None else caster(text, cursor)
        written = json.dumps(encode_value(value), ensure_ascii=False, separators=(',', ':'))
        written.encode('utf-8')
    except Exception:
        return 'refused', None
    return 'ok', written


def _door(oid: int, text: str, cursor: Any, room: int = database.MAX_RESULT_BYTES) -> Tuple[str, Optional[str]]:
    """The door's reply JSON for one wire text (its plan), or ``('refused', None)``; ``('over', None)`` past ``room``."""
    casters = _casters(cursor)
    plan = database._plan(oid, casters.get(oid), casters)
    try:
        written = plan.json(text, room, cursor)
        if written is not None:
            written.encode('utf-8')
    except Exception:
        return 'refused', None
    return ('over', None) if written is None else ('ok', written)


# ==== The corpus ===============================================================================

_TEXTS = [
    '',
    'plain',
    'quote"d',
    'back\\slash',
    'tab\tnew\nline\rcr',
    '\x01control\x1f',
    '\x7fdelete',
    'é',
    '日本語',
    '\U0001f600',
    '  padded  ',
    'NULL',
    '\u2028line sep',
]

_DATES = ['2020-01-01', '1999-12-31', 'infinity', '-infinity', '0044-03-15 BC', '0001-01-01']

#: Wire texts by type OID, as PostgreSQL's output functions write them (and a few they do not, which psycopg2's
#: caster reads or refuses: the door must answer the same).
CORPUS: Dict[int, List[str]] = {
    16: ['t', 'f', 'x'],
    20: ['0', '-1', '9223372036854775807', '-9223372036854775808', '42'],
    21: ['0', '-32768', '32767'],
    23: ['0', '-2147483648', '2147483647', '007'],
    26: ['0', '4294967295'],
    700: ['0', '-0', '1.5', '3.4028235e+38', 'NaN', 'Infinity', '-Infinity', '1e-45'],
    701: [
        '0',
        '-0',
        '1.5',
        '100000',
        '1e+15',
        '1e+16',
        '1.5e-07',
        '0.0001',
        'NaN',
        'Infinity',
        '-Infinity',
        '3.141592653589793',
        '1.7976931348623157e+308',
        '5e-324',
        '123456789012345680',
    ],
    1700: [
        '0',
        '-0',
        '1.10',
        '00012.50',
        '0.5',
        '0.000001',
        '0.0000001',
        '0.0000000',
        '0.000000',
        '-0.00001234',
        '-0.0000001234',
        '12345678901234567890.123456789',
        '1000000',
        'NaN',
        'Infinity',
        '-Infinity',
        '1' + '0' * 300,
    ],
    25: _TEXTS,
    1043: _TEXTS,
    1042: ['a   ', '    ', 'é  '],
    19: ['pg_class', 'quote"d'],
    18: ['a', '"'],
    705: ['unknown text'],
    17: ['\\x', '\\x00ff10', '\\x' + 'ab' * 1000, 'abc\\\\001', '\\x0'],
    114: [
        '{}',
        '[]',
        '1',
        '-0',
        '0',
        '1.0',
        '1E2',
        '1e400',
        '-1e400',
        '1e-400',
        '12345678901234567890',
        '"x"',
        '"\\u00e9\\/\\"\\\\\\b\\f\\n\\r\\t\\u0001"',
        ' { "a" : 1 , "b" : [ 1 , 2 ] } ',
        '\n[\n1,\n2\n]\n',
        '{"a":1,"a":2,"b":3}',
        '{"a":{"x":1,"x":{"y":2}}}',
        '{"$date":"x"}',
        '{"$object":{"a":1}}',
        '{"a":{"$bytes":"x"}}',
        '[{"$ts":"1"},{"$ts":"2","x":1}]',
        '{"\\u0024date":"x"}',
        '{"$decimal":{"$decimal":"1"}}',
        'null',
        'true',
        'false',
        '[[],[],{}]',
        '"\\ud83d\\ude00"',
        '"\\ud800"',
        '[[[[[[[[[[1]]]]]]]]]]',
        '{"":""}',
        '{"a\\"b":"c\\\\d"}',
        '[1, 2.50, -3e2, 0.1]',
        '"' + 'x' * 5000 + '"',
    ],
    3802: [
        '{}',
        '[]',
        '1',
        '"str"',
        'null',
        '{"a": 1, "b": [1, 2]}',
        '{"a": {}, "b": []}',
        '[1.0, 100, -0.5, 0.00000015]',
        '{"$date": "x"}',
        '{"": ""}',
        '{"a\\"b": "c\\\\d"}',
        '[[], [], {}]',
        '{"x": 1' + '0' * 400 + '}',
        '{"é": "日本", "k": "\\u0001"}',
        '{"a": [{"$object": 1}]}',
    ],
    199: ['{}', '{"{\\"a\\": 1}",NULL}', '{"[]","1","\\"s\\""}', '{"{\\"$date\\": \\"x\\"}"}'],
    3807: ['{"{\\"a\\": 1}","[1, 2]",NULL}', '{}'],
    1000: ['{t,f,NULL}', '{}', '{{t},{f}}', '[0:1]={t,f}'],
    1005: ['{1,-2,NULL}', '{}', '{{1,2},{3,4}}'],
    1007: [
        '{1,-2,NULL}',
        '{}',
        '{{1,2},{3,4}}',
        '[0:1]={1,2}',
        '[1:1][2:3]={{1,2}}',
        '{{{1}}}',
        '{{NULL,NULL},{NULL,1}}',
    ],
    1016: ['{9223372036854775807,-9223372036854775808}', '{}'],
    1028: ['{1,4294967295}'],
    1021: ['{1.5,NaN,-Infinity}'],
    1022: ['{1e+15,NaN,-Infinity,100000,-0,1.5e-07}', '{}', '{{1,2},{3,NULL}}'],
    1231: ['{1.10,NaN,0.0000001,NULL}', '{{1,2},{3,4}}', '{}', '{Infinity,-0,00012.50}'],
    1009: [
        '{a,"b c","d\\"e","f\\\\g",NULL,"NULL",""}',
        '{}',
        '{{a,b},{c,d}}',
        '{"é","日本","\U0001f600"}',
        '[2:3]={x,y}',
        '{"a,b","{}","tab\tx"}',
    ],
    1015: ['{a,NULL}'],
    1014: ['{"a   ",b}'],
    1002: ['{a,b}'],
    1003: ['{pg_class,"quote\\"d"}'],
    1001: ['{"\\\\x00ff",NULL,"\\\\x"}', '{}'],
    1115: [
        '{"2020-01-01 00:00:00","2020-01-01 10:00:00.5"}',
        '{infinity}',
        '{"infinity"}',
        '{NULL,"1999-12-31 23:59:59.999999"}',
    ],
    1182: ['{2020-01-01,NULL}', '{2020-01-01,infinity}', '{}'],
    1183: ['{10:00:00,24:00:00,"10:00:00.123456"}'],
    1185: ['{"2020-01-01 00:00:00+00","2020-01-01 10:00:00.5+05:30"}', '{infinity}'],
    1187: ['{"1 day","-00:00:01",NULL,"1 year 2 mons 3 days 04:05:06.7"}'],
    1270: ['{10:00:00+02,"10:00:00.5-05:30"}'],
    1082: _DATES,
    1083: ['10:00:00', '24:00:00', '10:00:00.123456', '00:00:00'],
    1114: ['2020-01-01 00:00:00', 'infinity', '-infinity', '2020-01-01 10:00:00.5', '10000-01-01 00:00:00'],
    1184: ['2020-01-01 10:00:00+02', '2020-01-01 10:00:00.5+05:53:28', 'infinity', '1900-01-01 00:00:00-00:01:15'],
    1186: ['1 day', '-00:00:01', '1 year 2 mons 3 days 04:05:06.7', '00:00:00', '-1 days +02:00:00'],
    1266: ['10:00:00+02', '10:00:00.5-05:30'],
    3904: ['[1,3)', 'empty', '(,)', '[1,)'],
    3905: ['{"[1,3)",empty,NULL}', '{}'],
    3906: ['[1.5,2.5]', '(,0.0000001)'],
    3912: ['[2020-01-01,2020-02-01)'],
    3908: ['["2020-01-01 00:00:00","2020-01-02 00:00:00")'],
    1041: ['{10.0.0.1/8,::1}'],
    651: ['{10.0.0.0/8}'],
    1040: ['{08:00:2b:01:02:03}'],
    2950: ['a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11', 'A0EEBC99-9C0B-4EF8-BB6D-6BB9BD380A11'],
    2951: [
        '{}',
        '{NULL}',
        '{a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11,NULL}',
        '{{a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11},{a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a12}}',
        '[1:1]={a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11}',
    ],
    HSTORE_OID: [
        '',
        '"a"=>"1"',
        '"k"=>NULL, "a"=>""',
        '"q\\"uote"=>"back\\\\slash", "=>"=>", "',
        '"é"=>"日本", "emoji"=>"\U0001f600"',
        '"nl"=>"line\nbreak", "tab"=>"\t", "ctl"=>"\x01", "del"=>"\x7f"',
        '"$date"=>"x"',
        '"$object"=>"x"',
        '"$date"=>"x", "b"=>"y"',
        '"a"=>1',
    ],
    HSTORE_ARRAY_OID: ['{"\\"a\\"=>\\"1\\"",NULL}', '{}'],
}

CASES = [(oid, text) for oid, texts in CORPUS.items() for text in texts]


def _case_id(case: Tuple[int, str]) -> str:
    oid, text = case
    return f'{oid}:{text[:24]!r}'


# ==== Byte identity with today's encoder ======================================================


def _holds_a_key_twice(text: str) -> bool:
    """Whether a JSON text holds an object with a key given twice (the door writes every member; json.loads dedups)."""

    def pairs(items: List[Tuple[str, Any]]) -> Dict[str, Any]:
        keys = [key for key, _ in items]
        if len(keys) != len(set(keys)):
            raise KeyError('twice')
        return dict(items)

    try:
        json.loads(text, object_pairs_hook=pairs)
    except KeyError:
        return True
    except ValueError:
        return False
    return False


@pytest.mark.parametrize('case', CASES, ids=[_case_id(case) for case in CASES])
def test_each_value_is_todays_reply_byte_for_byte(case, offline_cursor):
    oid, text = case
    expected = _today(oid, text, offline_cursor)
    got = _door(oid, text, offline_cursor)
    if expected[0] == 'ok' and got[0] == 'ok' and _holds_a_key_twice(text):
        # Review part 3, M1: a json object holding a key twice is written with every member (nothing kept per key),
        # so its bytes are not today's; the node's reading of them is: json.loads keeps the last value in the first
        # key's place, as the caster did, and the codec reads the same value from both
        assert decode_value(json.loads(got[1])) == decode_value(json.loads(expected[1])), (oid, text)
        return
    assert got == expected, (oid, text)


@pytest.mark.parametrize('case', CASES, ids=[_case_id(case) for case in CASES])
def test_each_value_is_counted_exactly_against_its_room(case, offline_cursor):
    # The bytes a value takes are counted as it is written: at exactly its size it is answered; one byte less and it
    # is past the room (the mutation pair of the count)
    oid, text = case
    state, written = _door(oid, text, offline_cursor)
    if state != 'ok':
        return
    size = len(written.encode('utf-8'))
    assert _door(oid, text, offline_cursor, room=size) == ('ok', written)
    assert _door(oid, text, offline_cursor, room=size - 1) == ('over', None)


def test_the_corpus_covers_every_type_the_door_shapes(offline_cursor):
    # Every caster psycopg2 and SQLAlchemy register has a plan the door writes from text (no type left on the caster
    # path), and the corpus holds a text for each family
    casters = _casters(offline_cursor)
    plans = {oid: database._plan(oid, caster, casters) for oid, caster in casters.items()}
    assert {oid for oid, plan in plans.items() if plan.family == 'caster'} == set()
    families = {database._plan(oid, casters.get(oid), casters).family for oid in CORPUS}
    assert families >= {'int', 'float', 'bool', 'decimal', 'text', 'bytea', 'json', 'jsonb', 'uuid', 'hstore'}
    assert families >= {'cast', 'array'}
    elements = {
        database._plan(oid, casters.get(oid), casters).element.family
        for oid in CORPUS
        if database._plan(oid, casters.get(oid), casters).family == 'array'
    }
    assert elements >= {'int', 'float', 'bool', 'decimal', 'text', 'bytea', 'json', 'jsonb', 'uuid', 'hstore', 'cast'}


def test_the_mutation_pairs_the_text_alone_is_not_todays_reply(offline_cursor):
    # Where the text as it stands is not today's reply, the door's writing is what makes it so: each of these differs
    # from its own text (a corpus that only held texts that are their own JSON would prove nothing)
    for oid, text in (
        (1700, '0.0000001'),
        (701, '100000'),
        (3802, '{"a": 1, "b": [1, 2]}'),
        (114, ' { "a" : 1 } '),
        # Not '{"a":1,"a":2}': since review part 3, M1 a key given twice is written with every member, as its text
        # (the node's json.loads reads the last value in the first key's place, as develop's caster did); the
        # corpus compares such texts by decoded value (_holds_a_key_twice)
        (114, '{"$date":"x"}'),
        (1007, '{{1,2},{3,4}}'),
        (1007, '[0:1]={1,2}'),
        (HSTORE_OID, '"$date"=>"x"'),
        (1000, '{t,f,NULL}'),
    ):
        state, written = _today(oid, text, offline_cursor)
        assert state == 'ok' and written != text, (oid, text)
        assert _door(oid, text, offline_cursor) == (state, written)


def test_a_row_is_todays_row_in_both_row_modes_duplicate_columns_included(offline_cursor):
    # A row's bytes: the values' JSON joined as a list, or as an object whose duplicated name keeps the last value in
    # the first one's place, as the dict today's reply was built from
    rows = [(23, '7'), (1700, '0.0000001'), (3802, '{"a": [1, 2]}'), (25, 'q"'), (1009, '{a,NULL}')]
    casters = _casters(offline_cursor)
    plans = [database._plan(oid, casters.get(oid), casters) for oid, _ in rows]
    frags = database._Frags(
        plan.json(text, 10**9, offline_cursor).encode('utf-8') for plan, (_, text) in zip(plans, rows)
    )
    values = [casters[oid](text, offline_cursor) for oid, text in rows]
    for names in (['a', 'b', 'c', 'd', 'e'], ['x', 'x', 'é', 't\tab', 'x']):
        # _as_row takes the fragments (it lets them go once joined, DA-13): each call is given its own list
        written, size = database._as_row(database._Frags(frags), 0, names, 0, 'object')
        expected = json.dumps(encode_value(dict(zip(names, values))), ensure_ascii=False, separators=(',', ':'))
        assert written == expected.encode('utf-8') and size == len(written)
    written, _ = database._as_row(database._Frags(frags), 0, [], 0, 'array')
    assert written == json.dumps(encode_value(values), ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    # The reply keeps the row as its bytes (RawJSON, M1), framed verbatim: the node reads back the same JSON
    replied = database._reply_rows([written])
    assert [type(row) for row in replied] == [RawJSON] and replied == [written]
    assert [json.loads(row) for row in replied] == [json.loads(written)]


def test_a_numeric_array_is_written_with_no_object_kept_per_element(offline_cursor):
    # Review M1: a numeric[] of a million elements was a million Decimals (about 240 bytes each against 17 of JSON)
    # before its row was sized. Written from its text, the peak is the output and one slice of pieces
    text = '{' + ','.join(str(n % 10) for n in range(1_000_000)) + '}'
    casters = _casters(offline_cursor)
    plan = database._plan(1231, casters[1231], casters)
    tracemalloc.start()
    try:
        written = plan.json(text, 10**9, offline_cursor)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert written is not None and peak < 3 * len(written), (peak, len(written))
    # The mutation pair: today's path (the caster's list of Decimals, then the codec) holds many times that
    tracemalloc.start()
    try:
        value = casters[1231](text, offline_cursor)
        peak_today = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert json.dumps(encode_value(value), ensure_ascii=False, separators=(',', ':')) == written
    del value
    assert peak_today > 5 * len(written), peak_today


def test_a_jsonb_of_many_empty_arrays_is_written_with_no_object_kept_per_element(offline_cursor):
    # Review M1: jsonb [[],[],...] is 3 bytes an element on the wire and 64 bytes of Python list each
    text = '[' + ', '.join(['[]'] * 500_000) + ']'
    casters = _casters(offline_cursor)
    plan = database._plan(3802, casters[3802], casters)
    tracemalloc.start()
    try:
        written = plan.json(text, 10**9, offline_cursor)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert written == '[' + ','.join(['[]'] * 500_000) + ']'
    assert peak < 3 * len(text), peak


def test_a_value_past_its_room_stops_as_it_is_written(offline_cursor):
    # A value is counted as it is written and stopped at the room: the work done past the room is never more than a
    # slice of pieces (a huge array refused at a small room builds nothing of its size)
    text = '{' + ','.join(['1.5'] * 1_000_000) + '}'
    casters = _casters(offline_cursor)
    plan = database._plan(1231, casters[1231], casters)
    tracemalloc.start()
    try:
        assert plan.json(text, 10_000, offline_cursor) is None
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < len(text) // 10, peak


def test_a_type_with_no_shaper_is_its_casters_up_to_a_mib_of_text(offline_cursor):
    # E-C9: a caster the door has no shaper for (none psycopg2 or SQLAlchemy registers) converts one value at a time,
    # and only a text of at most CASTER_TEXT_MAX; a longer one is past the cap
    seen = []

    def custom(text, cursor):
        seen.append(len(text))
        return {'n': len(text)}

    caster = extensions.new_type((99_999,), 'RR_TEST_CUSTOM', custom)
    plan = database._plan(99_999, caster, {99_999: caster})
    assert plan.family == 'caster'
    assert plan.json('x' * database.CASTER_TEXT_MAX, 10**9, offline_cursor) == f'{{"n":{database.CASTER_TEXT_MAX}}}'
    assert plan.json('x' * (database.CASTER_TEXT_MAX + 1), 10**9, offline_cursor) is None
    assert seen == [database.CASTER_TEXT_MAX]


# ==== Live: the corpus from the server's own output ============================================

#: Literals per base type the live corpus builds values, arrays and 2-D arrays of (cast by the server).
_LIVE_LITERALS: Dict[str, List[str]] = {
    'bool': ["'t'", "'f'"],
    'int2': ['0', '-32768'],
    'int4': ['7', '-2147483648'],
    'int8': ['9223372036854775807'],
    'oid': ['4294967295'],
    'float4': ["'1.5'", "'NaN'", "'-Infinity'", "'3.4028235e+38'"],
    'float8': ["'100000'", "'1e+16'", "'NaN'", "'5e-324'", "'-0'"],
    'numeric': ["'0.0000001'", "'NaN'", "'1.10'", "'-0.00001234'", "'Infinity'"],
    'text': ["'q\"d'", "E'back\\\\slash'", "E'tab\\tnl\\n'", "'é日😀'", "''", "'NULL'"],
    'varchar': ["'a,b'", "'{}'"],
    'bpchar': ["'a'::char(4)"],
    'name': ["'pg_class'"],
    'bytea': ["'\\x00ff'::bytea", "''::bytea"],
    'json': ['\' { "a" : 1 , "a" : 2 } \'', '\'{"$date": "x"}\'', '\'"\\u00e9"\'', "'1e400'"],
    'jsonb': ['\'{"a": [1.0, 0.00000015, {}], "b": null}\'', '\'{"$object": 1}\'', "'[[], {}]'"],
    'date': ["'2020-01-01'", "'infinity'"],
    'time': ["'24:00:00'", "'10:00:00.5'"],
    'timetz': ["'10:00:00+02'"],
    'timestamp': ["'2020-01-01 10:00:00.5'", "'infinity'"],
    'timestamptz': ["'2020-01-01 10:00:00.5+05:30'"],
    'interval': ["'1 year 2 mons 3 days 04:05:06.7'", "'-1 second'"],
    'uuid': ["'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11'"],
    'int4range': ["'[1,3)'", "'empty'"],
    'numrange': ["'(,1.5]'"],
    'inet': ["'10.0.0.1/8'"],
    'macaddr': ["'08:00:2b:01:02:03'"],
}


@pytest.fixture(scope='module')
def live_cursor():
    """A psycopg2 cursor on ``RR_TEST_PG_DSN`` (as SQLAlchemy registers uuid on it); skipped without it."""
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN to build the shaping corpus from a live PostgreSQL server')
    from sqlalchemy.engine import make_url

    url = make_url(dsn)
    params = url.translate_connect_args(username='user', database='dbname')
    params.update({key: value for key, value in url.query.items() if isinstance(value, str)})
    conn = psycopg2.connect(**params)
    conn.autocommit = True
    extras.register_uuid(conn_or_curs=conn)
    cursor = conn.cursor()
    try:
        yield cursor
    finally:
        cursor.close()
        conn.close()


def _live_texts(cursor: Any, sql: str) -> List[Tuple[int, Optional[str]]]:
    """Each column of ``sql``'s one row as its type OID and the server's own text (raw text for every OID)."""
    extensions.register_type(database._raw_text_type(database._connection_casters(cursor)), cursor)
    cursor.execute(sql)
    row = cursor.fetchone()
    return [(column[1], value) for column, value in zip(cursor.description, row)]


def test_live_every_type_in_pg_type_with_a_caster_is_todays_reply_byte_for_byte(live_cursor):
    # The corpus from the server's own output: each base type's literals, as a value, a one-dimensional array with a
    # NULL, a two-dimensional array and an array with its own bounds, every OID pg_type names checked against today's
    cursor = live_cursor
    cursor.execute('SELECT typname FROM pg_catalog.pg_type WHERE typname = ANY(%s)', (list(_LIVE_LITERALS),))
    present = {name for (name,) in cursor.fetchall()}
    seen = set()
    for typname, literals in _LIVE_LITERALS.items():
        if typname not in present:
            continue
        values = ', '.join(f'({literal})::{typname}' for literal in literals)
        elements = ', '.join(f'({literal})::{typname}' for literal in literals)
        sql = (
            f'SELECT {values}, ARRAY[{elements}, NULL], ARRAY[ARRAY[{elements}], ARRAY[{elements}]], '
            f"('[3:' || (2 + {len(literals)}) || ']=' || (ARRAY[{elements}])::text)::{typname}[]"
        )
        for oid, text in _live_texts(cursor, sql):
            if text is None:
                continue
            seen.add(oid)
            got, expected = _door(oid, text, cursor), _today(oid, text, cursor)
            # json[] text is an array literal, not JSON: its elements' keys given twice show only in the bytes
            twice = _holds_a_key_twice(text) or (typname == 'json' and got != expected)
            if got[0] == expected[0] == 'ok' and twice:
                # A json key given twice: the node's reading is today's, the bytes are every member's (M1)
                assert decode_value(json.loads(got[1])) == decode_value(json.loads(expected[1])), (typname, oid, text)
                continue
            assert got == expected, (typname, oid, text)
    # The mutation pair: the server's own texts did reach the door as text, for scalars and arrays both
    assert {23, 1007, 1700, 1231, 3802, 114} <= seen
