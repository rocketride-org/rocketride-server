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
Review 327j H1, M2, M3 and cursors M1, live: what a row's whole path holds against the pool's count, and two refusals.

H1 and M2 (``slow``: one case per process, ``-k`` one, with
``RR_DOORS_MEMORY_BYTES=1``): the process's peak growth for one row of
about 20 MB, read whole (``read``) or as a door cursor's page (``cursor``),
against the pool's peak count, measured as the audit's own
``test_charge_vs_held`` measures it (its helpers), for each value shape of
the review, the long non-BMP run among them, as text and json; and a
cursor row of a large text and a tiny bytea against the text alone (the
bytea's slice pinned the row's whole buffer, M2).

M3: small rows (no chunking) of U+0001, kept as JSON six times their wire
bytes, are handed to the reply with at least what they keep counted.

cursors M1 (the review's LOW at database.py:4953): a value the reply cannot
carry (a BC date) refused mid-batch closes the cursor, so the next fetch is
told why and the handle's cursor slot is free for the cursor the words
suggest.

Live: ``RR_TEST_PG_DSN``; skipped without it.
"""

from __future__ import annotations

import os
from typing import Any, Dict, Tuple

import pytest

from ai.egress.doors.backend import KIND_CURSOR_GONE, KIND_QUERY, DoorQueryFailure
from ai.egress.doors.charge import release_reply
from ai.egress.doors.targets import Target

#: Each shape of the review: (repeated character, suffix, count): about 20 MB of text (U+0001 under the 64 MiB cap
#: once escaped, six bytes a character).
_SHAPES: Dict[str, Tuple[str, str, int]] = {
    'ascii': ("'k'", '', 20_000_000),
    'ascii+emoji': ("'k'", ' || pg_catalog.chr(128512)', 20_000_000),
    'newlines': ('pg_catalog.chr(10)', '', 10_000_000),
    'u0001': ('pg_catalog.chr(1)', '', 3_400_000),
    'u0001+emoji': ('pg_catalog.chr(1)', ' || pg_catalog.chr(128512)', 3_400_000),
    'non_bmp': ('pg_catalog.chr(128512)', '', 5_000_000),
}

_SLACK = 32 * 2**20


def _sql(shape: str, form: str) -> str:
    char, suffix, count = _SHAPES[shape]
    value = f'pg_catalog.repeat({char}, {count}){suffix}'
    return f'SELECT {value} AS v' if form == 'text' else f'SELECT pg_catalog.to_json({value}) AS v'


def _door(key: str) -> Any:
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN')
    from ai.egress.doors.database import DatabaseBackend

    return DatabaseBackend(Target(key=key, kind='org', owner_id='o', org_id='o', dialect='postgresql', url=dsn))


def _measure(run: Any) -> Tuple[int, int, int]:
    from tests.ai.egress.doors.audit import test_charge_vs_held as audit

    grew, _, charged, wire = audit._measure(run)
    return grew, charged, wire


def _read(sql: str) -> Any:
    from tests.ai.egress.doors.audit import test_charge_vs_held as audit

    return audit._read(sql)


def _page(sql: str) -> Any:
    from tests.ai.egress.doors.audit import test_charge_vs_held as audit

    return audit._page(sql)


@pytest.mark.slow
@pytest.mark.parametrize('path', ['read', 'cursor'])
@pytest.mark.parametrize('form', ['text', 'json'])
@pytest.mark.parametrize('shape', list(_SHAPES))
def test_one_rows_whole_path_holds_no_more_than_the_pool_counts(shape, form, path):
    # 327j H1: one emoji, a newline or a control character made a row hold up to 17 times its charge
    sql = _sql(shape, form)
    grew, charged, wire = _measure(_read(sql) if path == 'read' else _page(sql))
    print(
        f'\n{shape} {form} {path}: wire {wire / 2**20:.0f} MiB; charged {charged / 2**20:.0f} MiB '
        f'({charged / max(wire, 1):.1f}x); held {grew / 2**20:.0f} MiB ({grew / max(wire, 1):.1f}x)'
    )
    assert grew <= charged + _SLACK, f'{shape} {form} {path}: held {grew} against {charged} charged'


@pytest.mark.slow
@pytest.mark.parametrize('with_bytea', [False, True])
def test_a_cursor_row_of_a_large_text_and_a_tiny_bytea_holds_no_more_than_the_pool_counts(with_bytea):
    # 327j M2: under the chunk guard (a door cursor) the bytea's slice of the row's one buffer kept the buffer
    # alive while the text was shaped
    extra = ", pg_catalog.decode('00112233445566778899', 'hex') AS b" if with_bytea else ''
    sql = f'SELECT pg_catalog.repeat(pg_catalog.chr(128512), 5000000) AS v{extra}'
    grew, charged, wire = _measure(_page(sql))
    print(f'\nbytea={with_bytea}: wire {wire / 2**20:.0f} MiB; charged {charged / 2**20:.0f}; held {grew / 2**20:.0f}')
    assert grew <= charged + _SLACK


#: Shapes whose replies a read, execute and a door cursor must give byte for byte alike (327j D41): small rows, NULLs,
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
    # 327j D41: a read's and execute's queries are chunk-guarded now, as the door's cursor's always were; what the
    # node receives is the same bytes on every path (an old-against-new run over this corpus matched frame for frame)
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


@pytest.mark.slow
def test_a_bytea_read_is_answered_below_its_hex_cap_and_refused_past_it_holding_nothing_uncounted():
    # 327j D41 made a result's cap its reply's for text and json. One row is still sized on the server by its text
    # (the chunk guard: octet_length of its output), and a bytea's text is its hex, twice its bytes: 30 MiB of bytea
    # (60 MiB of hex) is answered, holding no more than the pool counts; 40 MiB (80 MiB of hex, 53 MiB of base64)
    # is refused in the words a result past the cap always got, as on develop, its data never sent (the guard sends
    # the row as NULLs). F69 sizes a bytea by its reply; its acceptance is the 40 MiB read answered.
    from ai.egress.doors.database import _too_many_bytes
    from ai.egress.doors.memory import MEMORY

    answered = "SELECT pg_catalog.decode(pg_catalog.repeat('ab', 31457280), 'hex') AS y"
    grew, charged, _ = _measure(_read(answered))
    print(f'\n30 MiB bytea read: charged {charged / 2**20:.0f} MiB; held {grew / 2**20:.0f} MiB')
    assert charged > 0 and grew <= charged + _SLACK

    refused = "SELECT pg_catalog.decode(pg_catalog.repeat('ab', 41943040), 'hex') AS y"
    door = _door('audit:bytea-40')
    try:
        before = MEMORY.used
        with pytest.raises(DoorQueryFailure) as failed:
            door.call('read', {'sql': refused}, None)
        assert str(failed.value) == str(_too_many_bytes())
        assert MEMORY.used == before
    finally:
        door.close()


def test_a_reply_just_past_64_mib_is_refused_in_the_words_and_class_it_always_got():
    # 327j D41: the boundary is the reply's: one text value whose reply is the cap and a byte (its quotes and the
    # row's brackets) is refused as a result too large, the class and the words unchanged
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
    # 327j M3: 20 KB rows of U+0001 (no chunking: the gate's 3 x wire) kept as 120 KB of JSON each; the hand-over
    # clamped to what the gate held, so the reply went to its write with about half its size counted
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
    # Review 327j cursors M1: the refusal left the cursor open past the rows the node never got; the next fetch was
    # answered the rows after them, and the handle's one cursor slot was held for ten minutes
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
