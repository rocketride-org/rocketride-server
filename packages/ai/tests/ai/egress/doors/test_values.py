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
Tests for ai.egress.doors.values: the tagged values the doors carry both ways.
"""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

import pytest

from ai.egress.doors.values import ESCAPE, decode_params, decode_value, encode_rows, encode_value

# ==== Reading ==================================================================


def test_each_tag_is_read_as_its_type():
    assert decode_value({'$bytes': 'aGk='}) == b'hi'
    assert decode_value({'$decimal': '1.10'}) == Decimal('1.10')
    assert str(decode_value({'$decimal': '1.10'})) == '1.10'
    assert decode_value({'$ts': '2026-01-02T03:04:05'}) == datetime(2026, 1, 2, 3, 4, 5)
    assert decode_value({'$date': '2026-01-02'}) == date(2026, 1, 2)
    assert decode_value({'$time': '03:04:05.250000'}) == time(3, 4, 5, 250000)


def test_a_timestamp_keeps_its_offset_and_z_is_utc():
    assert decode_value({'$ts': '2026-01-02T03:04:05+02:00'}).utcoffset() == timedelta(hours=2)
    assert decode_value({'$ts': '2026-01-02T03:04:05Z'}) == datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    assert decode_value({'$time': '03:04:05Z'}).utcoffset() == timedelta(0)


def test_json_native_values_pass_as_they_are():
    for value in (None, True, False, 0, 7, 1.5, '', 'text', '$bytes'):
        assert decode_value(value) == value


def test_tags_are_read_inside_lists_and_objects():
    value = {'a': [{'$bytes': 'AA=='}, {'b': {'$date': '2026-01-02'}}], 'c': 1}
    assert decode_value(value) == {'a': [b'\x00', {'b': date(2026, 1, 2)}], 'c': 1}


def test_an_object_that_only_looks_like_a_tag_is_an_object():
    # A second key, or a value that is not a string, makes it plain data
    assert decode_value({'$bytes': 'aGk=', 'other': 1}) == {'$bytes': 'aGk=', 'other': 1}
    assert decode_value({'$decimal': 5}) == {'$decimal': 5}
    assert decode_value({'$unknown': 'x'}) == {'$unknown': 'x'}


@pytest.mark.parametrize(
    'tag, text',
    [('$bytes', 'not base64!'), ('$decimal', 'one'), ('$ts', 'yesterday'), ('$date', '2026-13-45'), ('$time', '25:99')],
)
def test_a_tag_that_does_not_parse_is_refused_naming_the_tag_not_the_value(tag, text):
    with pytest.raises(ValueError) as caught:
        decode_value({tag: text})
    assert tag in str(caught.value)
    assert text not in str(caught.value)


def test_decode_params_takes_a_list_an_object_or_none():
    assert decode_params(None) is None
    assert decode_params([1, {'$decimal': '2'}]) == [1, Decimal('2')]
    assert decode_params({'x': {'$bytes': 'aGk='}}) == {'x': b'hi'}
    with pytest.raises(ValueError):
        decode_params('1, 2')


# ==== Writing ==================================================================


def test_each_type_is_written_as_its_tag():
    assert encode_value(b'hi') == {'$bytes': 'aGk='}
    assert encode_value(bytearray(b'hi')) == {'$bytes': 'aGk='}
    assert encode_value(memoryview(b'hi')) == {'$bytes': 'aGk='}
    assert encode_value(Decimal('1.10')) == {'$decimal': '1.10'}
    assert encode_value(datetime(2026, 1, 2, 3, 4, 5)) == {'$ts': '2026-01-02T03:04:05'}
    assert encode_value(date(2026, 1, 2)) == {'$date': '2026-01-02'}
    assert encode_value(time(3, 4, 5)) == {'$time': '03:04:05'}


def test_json_native_values_are_written_as_they_are():
    for value in (None, True, 0, 7, 1.5, 'text'):
        assert encode_value(value) is value


def test_any_other_type_is_written_as_its_text():
    key = uuid.UUID('12345678-1234-5678-1234-567812345678')
    assert encode_value(key) == str(key)
    assert encode_value(timedelta(seconds=90)) == str(timedelta(seconds=90))


def test_rows_are_written_inside_objects_and_lists():
    rows = [{'a': b'\x00', 'b': (1, Decimal('2'))}, [date(2026, 1, 2), None], {1: 'key'}]
    encoded = encode_rows(rows)
    assert encoded == [
        {'a': {'$bytes': 'AA=='}, 'b': [1, {'$decimal': '2'}]},
        [{'$date': '2026-01-02'}, None],
        {'1': 'key'},
    ]
    # What goes back is JSON as it is
    json.dumps(encoded)


def test_every_tagged_type_round_trips():
    values = [
        b'\x00\xffbytes',
        Decimal('-12345.678900'),
        datetime(2026, 1, 2, 3, 4, 5, 6),
        datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone(timedelta(hours=-5))),
        date(2026, 1, 2),
        time(23, 59, 59, 999999),
        {'nested': [b'x', Decimal('0.1')]},
    ]
    for value in values:
        wire = json.loads(json.dumps(encode_value(value)))
        assert decode_value(wire) == value


# ==== Data that looks like a tag (review M8) ======================================


def test_an_object_that_looks_like_a_tag_is_written_escaped_and_read_back_as_itself():
    # Failing first: a graph property {"$date": "x"} (the MongoDB export shape) went back as it was, and the node's
    # reader took it for a tag: a ValueError for every query returning it, or a date where the data held an object
    assert ESCAPE == '$object'
    for data in ({'$date': 'x'}, {'$decimal': '1'}, {'$bytes': 'aGk='}, {'$ts': 'now'}, {'$time': 5}, {'$object': {}}):
        wire = json.loads(json.dumps(encode_value(data)))
        assert wire == {'$object': data}
        assert decode_value(wire) == data


def test_a_parameter_that_looks_like_a_tag_is_the_object_not_its_type():
    # Failing first: {'$decimal': '1'} as a parameter was bound as Decimal('1'). Sent escaped it is the object
    assert decode_params({'p': {'$object': {'$decimal': '1'}}}) == {'p': {'$decimal': '1'}}
    assert decode_params([{'$object': {'$bytes': 'aGk='}}]) == [{'$bytes': 'aGk='}]


def test_real_tags_and_other_objects_are_not_escaped():
    # The mutation pair: a real tag still travels as the tag, and an object of two keys, or of one key that is not
    # a tag, goes as it is
    assert encode_value(Decimal('1')) == {'$decimal': '1'}
    assert decode_value({'$decimal': '1'}) == Decimal('1')
    assert encode_value({'$date': 'x', 'other': 1}) == {'$date': 'x', 'other': 1}
    assert encode_value({'date': 'x'}) == {'date': 'x'}
    assert encode_value({}) == {}


def test_escaped_objects_round_trip_nested_and_hold_real_tags_inside():
    values = [
        {'$date': date(2026, 1, 2)},
        {'$object': {'$date': 'x'}},
        {'a': [{'$ts': 'not a time'}, {'$bytes': b'\x00'}]},
        [{'$decimal': Decimal('2.50')}],
        {'$object': {'$object': 1}},
    ]
    for value in values:
        wire = json.loads(json.dumps(encode_value(value)))
        assert decode_value(wire) == value
    # The first travels as the object escaped, its value a real tag
    assert encode_value({'$date': date(2026, 1, 2)}) == {'$object': {'$date': {'$date': '2026-01-02'}}}


def test_an_unescaped_tag_key_with_a_value_that_is_not_a_string_is_still_data():
    # A sender that does not escape keeps reading as it did: such an object was never a tag
    assert decode_value({'$decimal': 5}) == {'$decimal': 5}
    assert decode_value({'$object': 5}) == {'$object': 5}
