# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A number a database returns reaches a tool's JSON answer exactly: never rounded through a float, never ``inf``.

R398: the database and graph tools ran ``float()`` on every number that was not a Python int or float, so a
NUMERIC beyond float range came back ``inf``, and a large exact value or a long numpy integer lost its last digits.
Each failing-first case below says what ``float()`` gave; the tools now answer through ``ai.common.utils.json_number``.
"""

import json
import math
from decimal import Decimal
from fractions import Fraction

import pytest

from ai.common.database.db_connection import sanitize_row, sanitize_value

BEYOND_FLOAT = Decimal('1E+400')
TOO_MANY_DIGITS = Decimal('12345678901234567890.5')


def test_a_decimal_beyond_float_range_comes_back_exact_never_inf():
    # Failing first: float() made it inf, which JSON cannot carry (json.dumps wrote Infinity)
    assert math.isinf(float(BEYOND_FLOAT))
    assert sanitize_value(BEYOND_FLOAT) == '1E+400'
    assert sanitize_value(-BEYOND_FLOAT) == '-1E+400'
    assert json.loads(json.dumps(sanitize_row({'n': BEYOND_FLOAT}))) == {'n': '1E+400'}


def test_a_decimal_with_more_digits_than_a_float_holds_comes_back_exact():
    # Failing first: float() kept 17 significant digits and dropped the rest
    assert Decimal(repr(float(TOO_MANY_DIGITS))) != TOO_MANY_DIGITS
    assert sanitize_value(TOO_MANY_DIGITS) == '12345678901234567890.5'


@pytest.mark.parametrize(
    'value, expected',
    [
        (Decimal('12.50'), 12.5),
        (Decimal('0.1'), 0.1),
        (Decimal('-3'), -3.0),
        (Decimal('1E+300'), 1e300),
        (Decimal('0'), 0.0),
    ],
)
def test_an_ordinary_decimal_is_the_json_number_it_was(value, expected):
    # Unchanged: a value a float holds exactly, as its shortest text reads, stays a number
    result = sanitize_value(value)
    assert isinstance(result, float) and result == expected


def test_a_money_like_column_stays_a_number_in_every_row():
    # Two decimal places at ordinary magnitudes, as NUMERIC(12,2) or MONEY returns them: every row a JSON number,
    # never text, so a column of prices reads as numbers throughout
    column = [
        Decimal('0.00'),
        Decimal('0.01'),
        Decimal('0.10'),
        Decimal('19.99'),
        Decimal('-42.10'),
        Decimal('1234.56'),
        Decimal('99999.95'),
        Decimal('1000000.00'),
        Decimal('9999999999.99'),
    ]
    rows = [sanitize_row({'price': value}) for value in column]
    assert all(isinstance(row['price'], float) for row in rows)
    assert [Decimal(repr(row['price'])) for row in rows] == column
    assert json.loads(json.dumps(rows)) == [{'price': float(value)} for value in column]


@pytest.mark.parametrize('text', ['NaN', 'Infinity', '-Infinity', 'sNaN'])
def test_a_decimal_that_is_no_number_comes_back_as_its_text(text):
    assert sanitize_value(Decimal(text)) == str(Decimal(text))


def test_a_big_integer_is_carried_as_the_integer_it_is():
    # A Python int of any size is already exact (JSON carries it); an integer of another type is that int
    big = 2**80 + 1
    assert sanitize_value(big) == big
    np = pytest.importorskip('numpy')
    long_value = np.int64(2**62 + 1)
    # Failing first: float() made it 4611686018427387904.0, its last digit gone
    assert int(float(long_value)) != 2**62 + 1
    assert sanitize_value(long_value) == 2**62 + 1 and isinstance(sanitize_value(long_value), int)
    assert sanitize_value(np.float64(2.5)) == 2.5


def test_a_numeric_string_a_driver_returns_stays_the_string_it_is():
    assert sanitize_value('12345678901234567890.123456789') == '12345678901234567890.123456789'


def test_another_numeric_type_is_its_float_only_when_the_float_equals_it():
    assert sanitize_value(Fraction(1, 2)) == 0.5
    assert sanitize_value(Fraction(1, 3)) == '1/3'


def test_the_graph_tools_answer_numbers_by_the_same_rule():
    from ai.common.graph.graph_instance_base import GraphInstanceBase

    assert GraphInstanceBase._sanitize_value(BEYOND_FLOAT) == '1E+400'
    assert GraphInstanceBase._sanitize_value(Decimal('12.50')) == 12.5
    assert GraphInstanceBase._sanitize_value({'n': TOO_MANY_DIGITS, 'm': [Decimal('0.1')]}) == {
        'n': '12345678901234567890.5',
        'm': [0.1],
    }
