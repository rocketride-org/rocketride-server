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
Large bound lists written by the door, byte for byte as psycopg2 writes them, without holding the interpreter (DA-11).

The parity tests hold :func:`prequote` to psycopg2's own adaptation: numbers,
bools and NULLs (written by the door) against ``adapt(list).getquoted()``
offline; strings and bytes (adapted per element on the connection) against
the driver's own on a live connection (``RR_TEST_PG_DSN``).
"""

import os
import random
import threading
import time
from decimal import Decimal

import pytest

psycopg2 = pytest.importorskip('psycopg2')
from psycopg2.extensions import adapt  # noqa: E402

from ai.common.database.statements import wire_check_values  # noqa: E402
from ai.egress.doors import prequote as prequote_module  # noqa: E402
from ai.egress.doors.prequote import (  # noqa: E402
    PREQUOTE_CHUNK,
    PREQUOTE_ELEMENTS,
    PreQuoted,
    count_elements,
    prequote,
    prequote_values,
    wire_values,
)


def _never() -> None:
    """A deadline that never passes."""


def _theirs(value):
    """psycopg2's own bytes for a value with no connection (numbers, bools and NULLs need none)."""
    return adapt(value).getquoted()


# ==== Parity: numbers, bools and NULLs, offline ==================================

SHAPES = [
    [1, 2, 3],
    [-1, 0, 5],
    [1.5, -2.25, float('nan'), float('inf'), float('-inf'), 1e300, 0.1, -0.0, 5e-324],
    [True, False, None],
    [Decimal('1.10'), Decimal('-3'), Decimal('NaN'), Decimal('Infinity'), Decimal('-Infinity'), Decimal('1E+5')],
    [Decimal('-0'), Decimal('0E-10'), Decimal('sNaN')],
    [[1, 2], [3, None]],
    [],
    [[], []],
    [None],
    [None, None],
    [[None], [None]],
    [[None, 1], [None]],
    [[1], []],
    [None, 1],
    [1, None],
    [2**70, -(2**70)],
    [[[1, None], [None, None]], [[None]]],
    [[], [None]],
    [[None], []],
    [True, 1, 1.0, Decimal(1)],
]


@pytest.mark.parametrize('value', SHAPES, ids=[repr(shape)[:40] for shape in SHAPES])
def test_a_list_of_plain_scalars_is_written_byte_for_byte_as_psycopg2_writes_it(value):
    assert prequote(value, None, _never).quoted == _theirs(value)


def test_random_nested_lists_of_plain_scalars_are_written_as_psycopg2_writes_them():
    rng = random.Random(1205)
    leaves = [None, None, 0, -1, 7, 2**64, -(2**40), 0.5, -1.25, float('nan'), True, False, Decimal('-2.50')]

    def shape(depth):
        if depth == 0 or rng.random() < 0.3:
            return [rng.choice(leaves) for _ in range(rng.randint(0, 4))]
        return [shape(depth - 1) for _ in range(rng.randint(0, 3))]

    for _ in range(3000):
        value = shape(rng.randint(0, 3))
        assert prequote(value, None, _never).quoted == _theirs(value), value


def test_a_frame_sized_list_is_the_same_bytes_and_is_stood_in_for_by_its_first_element():
    value = [i % 1000 - 500 for i in range(200_000)]
    written = prequote(value, None, _never)
    assert written.quoted == _theirs(value)
    assert written.standin == _theirs(value[:1])
    nested = [[0] * 50_000, [1] * 50_000]
    assert prequote(nested, None, _never).standin == _theirs([[0]])


# ==== When the door writes a list, and what psycopg2 then does with it ============


def test_only_a_list_of_the_threshold_or_more_elements_is_written_by_the_door_counted_through_nesting():
    assert count_elements([0] * (PREQUOTE_ELEMENTS - 1)) == PREQUOTE_ELEMENTS - 1
    assert count_elements([[0] * PREQUOTE_ELEMENTS]) == PREQUOTE_ELEMENTS
    assert count_elements((0,) * PREQUOTE_ELEMENTS) == 0  # a tuple is psycopg2's (...) and never an array
    assert count_elements('x' * PREQUOTE_ELEMENTS) == 0
    small, large = [1, 2], [[0] * PREQUOTE_ELEMENTS]
    sent = prequote_values({'p1': small, 'p2': large, 'p3': 'text'}, None, _never)
    assert sent['p1'] is small and sent['p3'] == 'text'
    assert isinstance(sent['p2'], PreQuoted) and sent['p2'].quoted == _theirs(large)
    assert prequote_values(None, None, _never) is None


def test_psycopg2_puts_a_written_list_in_place_as_it_stands():
    written = PreQuoted(b'ARRAY[1,2]', None)
    assert adapt(written) is written and adapt(written).getquoted() == b'ARRAY[1,2]'


def test_the_wire_check_reads_a_plain_lists_stand_in_and_a_list_of_strings_whole():
    plain = PreQuoted(b'ARRAY[0,0,0]', b'ARRAY[0]')
    text = PreQuoted(b"ARRAY['a','b']", None)
    checked = wire_check_values(wire_values({'p1': plain, 'p2': text}))
    assert checked['p1'].getquoted() == b'ARRAY[0]'
    assert checked['p2'] is text


# ==== The interpreter is given up, and the deadline is looked at ================


def test_writing_a_large_list_gives_up_the_interpreter_so_another_thread_keeps_running():
    # The acceptance shape of DA-11 at a size a unit test affords: another thread's longest wait for the
    # interpreter while the door writes a 3,000,000-element list stays far under the time the writing takes
    gaps, stop = [], threading.Event()

    def other_tenant():
        last = time.perf_counter()
        while not stop.is_set():
            now = time.perf_counter()
            gaps.append(now - last)
            last = now
            time.sleep(0.001)

    thread = threading.Thread(target=other_tenant, daemon=True)
    thread.start()
    started = time.perf_counter()
    prequote([0] * 3_000_000, None, _never)
    took = time.perf_counter() - started
    stop.set()
    thread.join(5)
    assert max(gaps) < max(0.25, took / 4), (max(gaps), took)


def test_the_deadline_is_looked_at_every_chunk_and_stops_the_writing():
    calls = []

    class Late(Exception):
        pass

    def check():
        calls.append(1)
        if len(calls) == 3:
            raise Late

    with pytest.raises(Late):
        prequote([0] * (PREQUOTE_CHUNK * 10), None, check)
    assert len(calls) == 3


def test_the_chunk_is_ten_thousand_elements():
    assert prequote_module.PREQUOTE_CHUNK == 10_000 and prequote_module.PREQUOTE_ELEMENTS == 10_000


# ==== Parity on a live connection: strings, bytes and mixed lists ================

DSN = os.environ.get('RR_TEST_PG_DSN')


@pytest.mark.skipif(not DSN, reason='set RR_TEST_PG_DSN to a PostgreSQL to compare against the driver on it')
def test_live_lists_of_strings_bytes_and_mixed_values_are_written_as_psycopg2_writes_them_on_the_connection():
    connection = psycopg2.connect(DSN)
    try:
        with connection.cursor() as cursor:
            cursor.execute('SET standard_conforming_strings = on')
            cursor.execute("SET client_encoding = 'UTF8'")
        values = [
            ['plain', "it's", 'back\\slash', 'é ✓ 漢', '', None, 'x' * 1000],
            [b'\x00\xff', b'', None],
            [1, 'one', None, 2.5, True],
            [['a', None], ['b', "c'd"]],
            [str(i) for i in range(PREQUOTE_ELEMENTS + 5)],
        ]
        for value in values:
            theirs = adapt(value)
            theirs.prepare(connection)
            assert prequote(value, connection, _never).quoted == theirs.getquoted(), value[:5]
            # And through a statement: psycopg2 puts the door's bytes where its own would be
            with connection.cursor() as cursor:
                assert cursor.mogrify('SELECT %(p)s', {'p': prequote(value, connection, _never)}) == cursor.mogrify(
                    'SELECT %(p)s', {'p': value}
                )
        with pytest.raises(ValueError, match='NUL'):
            prequote(['a\x00b'], connection, _never)
        with connection.cursor() as cursor:
            cursor.execute('SELECT %(p)s', {'p': prequote([1, None, 3], connection, _never)})
            assert cursor.fetchone()[0] == [1, None, 3]
    finally:
        connection.close()
