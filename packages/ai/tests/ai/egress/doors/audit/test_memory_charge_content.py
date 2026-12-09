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
Live: replies alike on every path, what small rows keep counted, and two refusals.

Small rows (no chunking) of U+0001, kept as JSON six times their wire
bytes, are handed to the reply with at least what they keep counted.

A value the reply cannot carry (a BC date) refused mid-batch closes the
cursor, so the next fetch is told why and the handle's cursor slot is free
for the cursor the words suggest.

Live: ``RR_TEST_PG_DSN``; skipped without it.
"""

from __future__ import annotations

import os
from typing import Any

import pytest

from ai.egress.doors.backend import KIND_CURSOR_GONE, KIND_QUERY, DoorQueryFailure
from ai.egress.doors.charge import release_reply
from ai.egress.doors.targets import Target


def _door(key: str) -> Any:
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN')
    from ai.egress.doors.database import DatabaseBackend

    return DatabaseBackend(Target(key=key, kind='org', owner_id='o', org_id='o', dialect='postgresql', url=dsn))


#: Shapes whose replies a read, execute and a door cursor must give byte for byte alike: small rows, NULLs,
#: every family, and large values of each kind (chunked), json's growth and escapes among them.
_CORPUS = {
    'small_mixed': "SELECT 1 AS i, 'a\"b\\c' AS t, NULL::text AS n, 1.50::numeric AS d, true AS b, "
    "'\\x0102'::bytea AS y, '{1,NULL,3}'::int[] AS a, '{\"a\": [1, 2.5e3, \"x\"]}'::json AS j, "
    '\'{"b": 1, "a": 2}\'::jsonb AS jb, \'2020-01-02\'::date AS dt',
    'many_small': 'SELECT g, repeat(chr(1), g % 50) AS t, g::numeric / 3 AS d FROM generate_series(1, 300) AS g',
    'large_emoji_text': "SELECT repeat('k', 200000) || chr(128512) AS v, 7 AS n",
    'large_u0001': 'SELECT repeat(chr(1), 100000) || chr(128512) AS v',
    'large_json': "SELECT to_json(repeat('k', 100000) || chr(1) || chr(128512)) AS j",
    'large_jsonb': "SELECT jsonb_build_object('a', repeat(chr(10), 50000), 'b', 1.5, 'c', '[]'::jsonb) AS j",
    'large_json_growth': "SELECT ('[' || string_agg('1e15', ',') || ']')::json AS j FROM generate_series(1, 20000)",
    'large_json_object_escape': "SELECT ('[' || string_agg('{\"$ts\": 0}', ',') || ']')::json AS j "
    'FROM generate_series(1, 10000)',
    'large_json_dupkeys': "SELECT ('{' || string_agg('\"k\": ' || g, ', ') || '}')::json AS j "
    'FROM generate_series(1, 20000) AS g',
    'large_json_noncanonical': "SELECT ('\"' || repeat('\\u00e9\\/', 20000) || '\"')::json AS j",
    'large_bytea': "SELECT decode(repeat('ab', 100000), 'hex') AS y, 'x' AS t",
    'large_mixed_row': "SELECT repeat('k', 100000) AS a, NULL::text AS n, decode('0011', 'hex') AS y, "
    "repeat(chr(233), 40000) AS b, '{1,2}'::int[] AS arr",
    'large_array': "SELECT array_agg(repeat('x', 10) || g) AS a FROM generate_series(1, 20000) AS g",
    'nulls_only': 'SELECT NULL::text AS a, NULL::json AS b, NULL::bytea AS c',
}


@pytest.mark.parametrize('shape', list(_CORPUS))
def test_a_read_and_execute_answer_what_the_door_cursor_answers_byte_for_byte(shape):
    # A read's and execute's queries are chunk-guarded, as the door cursor's are; what the node receives is the
    # same bytes on every path
    from ai.egress.doors import encode_message

    sql = _CORPUS[shape]
    door = _door(f'audit:corpus:{shape}')
    try:
        read, _ = door.call('read', {'sql': sql, 'rowMode': 'array', 'maxRows': 1000}, None)
        executed, _ = door.call('execute', {'sql': sql, 'rowMode': 'array', 'maxRows': 1000}, None)
        cursor = door.call('cursor_open', {'sql': sql, 'rowMode': 'array'}, None)[0]['cursorId']
        page, _ = door.call('cursor_fetch', {'cursorId': cursor, 'maxRows': 1000}, None)
        assert page['done'] is True
        frames = [encode_message({'rows': body['rows']}) for body in (read, executed, page)]
        assert frames[0] == frames[1] == frames[2], shape
    finally:
        door.close()


def test_a_reply_just_past_64_mib_is_refused_in_the_words_and_class_it_always_got():
    # The boundary is the reply's: one text value whose reply is the cap and a byte (its quotes and the row's
    # brackets) is refused as a result too large, in the class and words a result past the cap gets
    from ai.egress.doors.backend import KIND_OVERFLOW, MAX_RESULT_BYTES, DoorMemoryFailure
    from ai.egress.doors.database import _too_many_bytes

    door = _door('audit:reply-cap')
    try:
        with pytest.raises(DoorQueryFailure) as refused:
            door.call(
                'read',
                {'sql': f"SELECT pg_catalog.repeat('k', {MAX_RESULT_BYTES - 3}) AS v", 'rowMode': 'array'},
                None,
            )
        assert refused.value.kind == KIND_OVERFLOW and not isinstance(refused.value, DoorMemoryFailure)
        assert str(refused.value) == str(_too_many_bytes())
        # The mutation pair: one byte less is the cap itself, answered
        body, _ = door.call(
            'read', {'sql': f"SELECT pg_catalog.repeat('k', {MAX_RESULT_BYTES - 4}) AS v", 'rowMode': 'array'}, None
        )
        assert len(body['rows'][0]) == MAX_RESULT_BYTES
        body = None
    finally:
        door.close()


def test_small_rows_kept_larger_than_the_gate_reserved_are_handed_over_with_all_they_keep_counted():
    # 20 KB rows of U+0001 (no chunking: the gate reserves 3 x wire) are kept as 120 KB of JSON each; the hand-over
    # counts all they keep, not only what the gate reserved
    from ai.egress.doors.charge import Reply
    from ai.egress.doors.memory import MEMORY

    door = _door('audit:m3')
    try:
        before = MEMORY.used
        body, _ = door.call(
            'read', {'sql': 'SELECT pg_catalog.repeat(pg_catalog.chr(1), 20000) AS v FROM generate_series(1, 50)'}, None
        )
        assert isinstance(body, Reply) and len(body['rows']) == 50
        kept = sum(len(row) for row in body['rows'])
        assert kept >= 50 * 120000
        charge = body.charge
        assert charge is not None and charge.size >= kept, (charge and charge.size, kept)
        assert MEMORY.used - before >= kept
    finally:
        body = None
        door.close()


def test_a_cursor_whose_fetch_refused_a_value_mid_batch_is_closed_and_its_slot_is_free():
    # A refusal mid-batch closes the cursor: the next fetch is told why, never answered the rows after the refused
    # one, and the handle's one cursor slot is free at once
    door = _door('audit:cursor-refused')
    sql = (
        "SELECT g, CASE WHEN g = 40 THEN '0044-03-15 BC'::date ELSE '2020-01-01'::date END AS born "
        'FROM generate_series(1, 60) AS g ORDER BY g'
    )
    try:
        cursor = door.call('cursor_open', {'sql': sql}, None)[0]['cursorId']
        seen, refused = [], None
        for _ in range(10):
            try:
                page = door.call('cursor_fetch', {'cursorId': cursor, 'maxRows': 100}, None)[0]
            except DoorQueryFailure as exc:
                refused = exc
                break
            rows = page['rows']
            seen.extend(row[0] if isinstance(row, (list, tuple)) else row for row in rows)
            assert not page['done']
        assert refused is not None
        # Never a row at or past the one refused
        assert all(int(value) < 40 for value in seen if isinstance(value, (int, str))), seen
        words = str(refused)
        assert 'outside what the reply can carry' in words
        assert refused.kind in (KIND_QUERY, KIND_CURSOR_GONE)
        # The next fetch is told why
        with pytest.raises(DoorQueryFailure) as gone:
            door.call('cursor_fetch', {'cursorId': cursor, 'maxRows': 100}, None)
        assert gone.value.kind == KIND_CURSOR_GONE and 'outside what the reply can carry' in str(gone.value)
        # The slot is free: the cursor the words suggest opens at once
        again = door.call('cursor_open', {'sql': 'SELECT g, born::text FROM (' + sql + ') AS q'}, None)[0]
        page = door.call('cursor_fetch', {'cursorId': again['cursorId'], 'maxRows': 100}, None)[0]
        assert len(page['rows']) == 60
        # Called past the listener: what it would give back is given back here (the reply's charge, and the
        # failures this test kept, whose tracebacks hold this frame and its last page)
        release_reply(page)
        page = refused = gone = None
    finally:
        door.close()
