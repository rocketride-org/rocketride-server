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

# A whole real still matches its int
reals = IJson({'arr': []})
real = reals['arr']
real.append(1.0)
assert 1 in real, 'a whole real matches its int'
assert 2 not in real
real.append(2.0**40)
real.append(-2.0**40)
real.append(2.0**63)
real.append(2.0**64)
real.append(1.5)
assert 2**40 in real, 'a whole real above 32 bits matches its int'
assert -2**40 in real and 2**63 in real
assert 2**40 + 1 not in real and 2**64 not in real and -1 not in real
assert 2.0**40 not in real, 'a float is still not matched against a whole number'
)");
        return {};
    }));

    // A small unsigned item, which Python cannot store (IJson.cpp makes an
    // unsigned value only above the signed range), is found by its value
    engine::python::LockPython lock;
    json::Value value(json::arrayValue);
    value.append(json::Value::UInt64(5));
    REQUIRE(value[0u].type() == json::uintValue);
    py::object live = py::cast(engine::python::IJson(&value));
    REQUIRE(live.attr("__contains__")(5).cast<bool>());
    REQUIRE_FALSE(live.attr("__contains__")(6).cast<bool>());
}

// #3716: a string index with text before or after the number is refused, the
// array unchanged, instead of being read as the number
TEST_CASE("python::IJson refuses a string index with text around the number") {
    REQUIRE_NO_ERROR(callPython(localfcn()->Error {
        py::exec(R"(
from engLib import IJson

def raises(exc, fn):
    try:
        fn()
    except exc:
        return True
    return False

# Text after the number, and space before it
for index in ('1abc', ' 1'):
    holder = IJson({'arr': [1, 2, 3]})
    arr = holder['arr']

    def set_at():
        arr[index] = 1
    def get_at():
        return arr[index]
    def del_at():
        del arr[index]
    for action in (set_at, get_at, del_at):
        assert raises(RuntimeError, action), (index, action.__name__, 'did not raise')
        assert len(arr) == 3, (index, action.__name__, len(arr))
        assert holder.toDict() == {'arr': [1, 2, 3]}, (index, action.__name__, holder.toDict())
)");
        return {};
    }));
}

// #3716: insert and remove at an index
TEST_CASE("python::IJson insert and remove at an index") {
    // Converting the value runs the __str__ of its keys, which can remove
    // items from this very array. The index was in range before that and is
    // not after it: the insert is refused, it does not fill the gap with nulls
    SECTION("insert refuses an index the value's conversion put out of range") {
        REQUIRE_NO_ERROR(callPython(localfcn()->Error {
            py::exec(R"(
from engLib import IJson

arr = IJson([1, 2, 3])

class Shrinking:
    def __str__(self):
        arr.remove(0)
        arr.remove(0)
        return 'k'

raised = None
try:
    arr.insert(3, {Shrinking(): 1})
except ValueError as e:
    raised = str(e)
assert arr.toDict() == [3], arr.toDict()
assert raised == 'list index out of range', raised
)");
            return {};
        }));
    }

    // The index is read without running Python code: an int subclass's own
    // __int__ is never called
    SECTION("a valid index inserts and removes in the middle") {
        REQUIRE_NO_ERROR(callPython(localfcn()->Error {
            py::exec(R"(
from engLib import IJson

class Index(int):
    calls = 0
    def __int__(self):
        Index.calls += 1
        return 0

arr = IJson([1, 2, 3])
arr.insert(1, 9)
assert arr.toDict() == [1, 9, 2, 3], arr.toDict()
arr.remove(1)
assert arr.toDict() == [1, 2, 3], arr.toDict()
arr.insert(Index(1), 9)
assert arr.toDict() == [1, 9, 2, 3], arr.toDict()
arr.remove(Index(1))
assert arr.toDict() == [1, 2, 3], arr.toDict()
assert Index.calls == 0, Index.calls
)");
            return {};
        }));
    }
}
