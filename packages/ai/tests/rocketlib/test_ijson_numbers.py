# =============================================================================
# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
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
An integer a node reads out of engine JSON is an INTEGER, however big (R569).

``getPythonValue`` tested ``isInt()`` and then ``isDouble()``. ``isInt()`` is
int32, and ``isDouble()`` is true for an integral value as well, so every
integer too big for int32 reached node code as a FLOAT. A file size, a row
count, an epoch in milliseconds and an id all live up there: above 2^53 a
float silently loses whole numbers, and an id that arrives as 1.234e+18 is not
usable as a key at all.

These run through the real binding rather than over a stand-in, because the
defect was in the conversion itself: anything that mocked it would have
agreed with the bug.
"""

from __future__ import annotations

import pytest

from rocketlib import IJson

#: The first integer a float cannot tell from its neighbour.
BEYOND_FLOAT = 2**53 + 1

#: Bigger than int32, which is where the old code started losing them.
BEYOND_INT32 = 2**31 + 7

#: The whole int64 range, and the top of uint64 which does not fit in it.
INT64_MAX = 2**63 - 1
INT64_MIN = -(2**63)
UINT64_BIG = 2**63 + 12345


@pytest.mark.parametrize(
    'value',
    [
        0,
        1,
        -1,
        2**31 - 1,
        -(2**31),
        BEYOND_INT32,
        -BEYOND_INT32,
        2**53,
        BEYOND_FLOAT,
        -BEYOND_FLOAT,
        INT64_MAX,
        INT64_MIN,
        UINT64_BIG,
    ],
)
def test_an_integer_comes_back_an_integer_and_exactly_itself(value):
    """Type AND value: a float would pass an == test for the small ones and lose the big ones."""
    read = IJson({'n': value})['n']

    assert isinstance(read, int), f'{value} came back as {type(read).__name__}'
    assert not isinstance(read, bool), 'a bool is an int in Python; these are numbers'
    assert read == value


def test_the_two_values_a_float_cannot_tell_apart_stay_apart():
    """The point of the fix, in one assertion: 2^53 and 2^53+1 are one float and two integers."""
    assert float(2**53) == float(BEYOND_FLOAT), 'the premise: a float loses this distinction'

    first = IJson({'n': 2**53})['n']
    second = IJson({'n': BEYOND_FLOAT})['n']

    assert first != second
    assert second - first == 1


def test_a_real_number_is_still_a_float():
    """The fix must not turn a double into an integer on the way back.

    The values matter as much as the assertion. 1.5 and -0.25 are not whole,
    and 1e300 is past int64, so isInt64() refuses all three whichever way
    the engine asks - which means the first version of this case could not
    fail however wrong the code was. A WHOLE real inside the int64 range is
    the only shape that tests the claim: jsoncpp's isInt64() answers true
    for one, so an engine that asks "could this be an integer" rather than
    "is this an integer" turns 3e9 into an int and writes it back as one -
    a JSON type the pipeline never chose.
    """
    for value in (1.5, -0.25, 1e300, 3e9, -3e9, float(2**53)):
        read = IJson({'n': value})['n']
        assert isinstance(read, float), f'{value!r} came back as {type(read).__name__}'
        assert read == value


def test_a_whole_real_small_enough_for_an_int_still_arrives_as_one():
    """Pinned as EXISTING behaviour, not as a thing this change wants.

    jsoncpp's isInt() is true for a whole real inside int32, and the engine
    has read one as an integer since long before the int64 work: 3.0 arrives
    as 3. Nodes may be relying on either reading, so this change leaves it
    exactly as it was and pins it, so that whoever decides a real should
    always stay a real has to change this case on purpose.
    """
    read = IJson({'n': 3.0})['n']

    assert isinstance(read, int) and not isinstance(read, bool)
    assert read == 3


def test_a_magnitude_stored_as_an_integer_is_an_integer_whatever_the_width():
    """The other half: what R569 was for, and it must survive the narrowing."""
    for value in (3_000_000_000, -3_000_000_000, 2**53, 2**53 + 1, INT64_MAX):
        read = IJson({'n': value})['n']
        assert isinstance(read, int), f'{value} came back as {type(read).__name__}'
        assert read == value


def test_an_id_sized_integer_is_usable_as_a_key():
    """What a node actually does with one: it was arriving as 1.234e+18 and could not be."""
    snowflake = 1234567890123456789
    read = IJson({'id': snowflake})['id']

    assert {read: 'row'}[snowflake] == 'row'
    assert str(read) == str(snowflake)


def test_integers_nested_in_lists_and_objects_survive_too():
    """GetPythonValue is what reads a child as well, so the children are read the same way."""
    doc = IJson({'sizes': [BEYOND_FLOAT, INT64_MAX], 'inner': {'count': BEYOND_INT32}})

    sizes = doc['sizes']
    assert [int(n) for n in sizes] == [BEYOND_FLOAT, INT64_MAX]
    assert all(isinstance(n, int) for n in sizes)
    assert isinstance(doc['inner']['count'], int)


def test_to_dict_keeps_them_integers_as_well():
    """The owning snapshot a node takes must not undo it."""
    # rocketlib's IJson wraps the engine's, and its toDict is STATIC: it
    # takes the object to convert, so the call is not a method on it
    plain = IJson.toDict(IJson({'n': INT64_MAX, 'sizes': [BEYOND_FLOAT]}))

    assert isinstance(plain['n'], int) and plain['n'] == INT64_MAX
    assert isinstance(plain['sizes'][0], int) and plain['sizes'][0] == BEYOND_FLOAT


def test_the_static_to_dict_takes_the_ijson_its_docstring_promises():
    """It could not, before the fix beside this: the one input it documents always raised.

    ``IJson.toDict`` is a static method on a class that SUBCLASSES the
    engine's IJson, so it shadows the engine's own instance method of the
    same name. Its recursion called ``obj.toDict()``, which therefore
    reached this static method again with no argument and raised TypeError.
    Nothing caught it because the path is only taken for a rocketlib IJson -
    which is exactly what ``from rocketlib import IJson`` hands you.
    """
    nested = IJson({'outer': {'n': INT64_MAX}, 'items': [{'m': 7}]})

    plain = IJson.toDict(nested)

    assert isinstance(plain, dict)
    assert plain['outer']['n'] == INT64_MAX
    assert plain['items'][0]['m'] == 7
    # And a plain mapping still goes through untouched, as it always did
    assert IJson.toDict({'a': [1, 2]}) == {'a': [1, 2]}
