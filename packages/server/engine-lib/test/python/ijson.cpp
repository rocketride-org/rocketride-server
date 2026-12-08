// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

#include <pybind11/embed.h>

#include "test.h"

namespace py = pybind11;

// #3716: `in` on an IJson array with whole numbers beyond 32 bits.
// The checks are Python asserts: a failed one comes back from callPython as
// an Error, which REQUIRE_NO_ERROR reports
TEST_CASE("python::IJson in compares whole numbers at any width") {
    REQUIRE_NO_ERROR(callPython(localfcn()->Error {
        py::exec(R"(
from engLib import IJson

holder = IJson({'arr': []})
arr = holder['arr']
arr.append(2**40)
arr.append(1)
arr.append(2**64 - 1)
assert holder.toDict() == {'arr': [2**40, 1, 2**64 - 1]}, holder.toDict()
assert 2**40 in arr, 'a wide int is found'
assert 2**64 - 1 in arr, 'an int above the signed range is found'
assert 1 in arr
assert 2 not in arr
assert 2**32 + 1 not in arr, 'a wide int is not truncated to match 1'
assert 2**64 not in arr
assert 1.0 not in arr, 'a float is still not matched against a whole number'
assert True in arr, 'a bool still matches 1'
assert -1 not in arr and -2**70 not in arr and 2**70 not in arr

# `in` compares by value and never calls the item's own __eq__: that code
# could clear the parent and free the array while it is being scanned
class Loud(int):
    calls = 0
    def __eq__(self, other):
        Loud.calls += 1
        return False
    __hash__ = int.__hash__

assert Loud(1) in arr, 'an int subclass is matched by its value'
assert Loud(2**64 - 1) in arr and Loud(2) not in arr
assert Loud.calls == 0, Loud.calls

class Clearing(int):
    def __eq__(self, other):
        holder.clear()
        return False
    __hash__ = int.__hash__

assert Clearing(2**40) in arr
assert Clearing(7) not in arr
assert holder.toDict() == {'arr': [2**40, 1, 2**64 - 1]}, holder.toDict()
)");
        return {};
    }));
}

// #3716: del and index assignment on an IJson object and array
TEST_CASE("python::IJson del and index assignment") {
    SECTION("del and index assignment work, errors still raise") {
        REQUIRE_NO_ERROR(callPython(localfcn()->Error {
            py::exec(R"(
from engLib import IJson

def raises(exc, fn):
    try:
        fn()
    except exc:
        return True
    return False

obj = IJson({'k': 1, 'm': 2, '0': 'x'})
del obj['k']
assert obj.toDict() == {'m': 2, '0': 'x'}, obj.toDict()
del obj['0']
assert obj.toDict() == {'m': 2}, obj.toDict()

def del_missing():
    del obj['missing']
assert raises(ValueError, del_missing), 'del of a missing key still raises'

holder = IJson({'arr': [1, 2, 3]})
arr = holder['arr']
del arr[0]
assert holder.toDict() == {'arr': [2, 3]}, holder.toDict()

arr[0] = 99
assert holder.toDict() == {'arr': [99, 3]}, holder.toDict()
arr[3] = 7
assert holder.toDict() == {'arr': [99, 3, None, 7]}, holder.toDict()

def del_past_end():
    del arr[10]
def del_by_name():
    del arr['x']
def set_by_name():
    arr['x'] = 1
assert raises(ValueError, del_past_end), 'del past the end still raises'
assert raises(RuntimeError, del_by_name), 'del by a name on an array still raises'
assert raises(RuntimeError, set_by_name), 'assignment by a name on an array still raises'
assert holder.toDict() == {'arr': [99, 3, None, 7]}, holder.toDict()
)");
            return {};
        }));
    }

    SECTION("del of a slot that was never written removes it") {
        REQUIRE_NO_ERROR(callPython(localfcn()->Error {
            py::exec(R"(
from engLib import IJson

# arr[3] = 7 creates slot 3 only; slot 2 is not read before the del
holder = IJson({'arr': [99, 3]})
arr = holder['arr']
arr[3] = 7
del arr[2]
assert len(arr) == 3, len(arr)
assert holder.toDict() == {'arr': [99, 3, 7]}, holder.toDict()

# del of the last item keeps the unwritten slots before it
holder = IJson({'arr': []})
arr = holder['arr']
arr[3] = 7
del arr[3]
assert len(arr) == 3, len(arr)
assert holder.toDict() == {'arr': [None, None, None]}, holder.toDict()

holder = IJson({'arr': [5]})
arr = holder['arr']
arr[4] = 1
del arr[4]
assert len(arr) == 4, len(arr)
assert holder.toDict() == {'arr': [5, None, None, None]}, holder.toDict()
del arr[0]
assert holder.toDict() == {'arr': [None, None, None]}, holder.toDict()
)");
            return {};
        }));
    }

    SECTION("insert and remove refuse a negative index") {
        REQUIRE_NO_ERROR(callPython(localfcn()->Error {
            py::exec(R"(
from engLib import IJson

def raises(exc, fn):
    try:
        fn()
    except exc:
        return True
    return False

holder = IJson({'arr': [1, 2, 3]})
arr = holder['arr']
# remove first: without the fix it fails at once, where insert at -1 would
# walk and create about 4 billion slots before it got to fail
assert raises(RuntimeError, lambda: arr.remove(-1)), 'remove at -1 did not raise'
assert raises(RuntimeError, lambda: arr.insert(-1, 9)), 'insert at -1 did not raise'
assert holder.toDict() == {'arr': [1, 2, 3]}, holder.toDict()

arr.insert(1, 9)
assert holder.toDict() == {'arr': [1, 9, 2, 3]}, holder.toDict()
arr.remove(1)
assert holder.toDict() == {'arr': [1, 2, 3]}, holder.toDict()
arr.insert(3, 4)
assert holder.toDict() == {'arr': [1, 2, 3, 4]}, holder.toDict()
)");
            return {};
        }));
    }

    SECTION("an index that would wrap unsigned is refused, the array unchanged") {
        REQUIRE_NO_ERROR(callPython(localfcn()->Error {
            py::exec(R"(
from engLib import IJson

def raises(exc, fn):
    try:
        fn()
    except exc:
        return True
    return False

# A negative index written as a string, the largest unsigned index, and a
# string with text after the number
for index, exc in (('-1', RuntimeError), (4294967295, ValueError), ('-2', RuntimeError),
                   ('1abc', RuntimeError)):
    holder = IJson({'arr': [1, 2, 3]})
    arr = holder['arr']

    def set_at():
        arr[index] = 1
    def get_at():
        return arr[index]
    def del_at():
        del arr[index]
    for action in (set_at, get_at, del_at):
        assert raises(exc, action), (index, action.__name__, 'did not raise')
        # len first: a wrapped size would make toDict() walk 2**32 items
        assert len(arr) == 3, (index, action.__name__, len(arr))
        assert holder.toDict() == {'arr': [1, 2, 3]}, (index, action.__name__, holder.toDict())
)");
            return {};
        }));
    }
}
