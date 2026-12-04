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

// #3716: whole numbers beyond 32 bits through the Python JSON wrapper.
// Inside callPython the checks are CHECK, not REQUIRE: a failed REQUIRE throws
// through callPython, which is noexcept, and would abort the whole run
TEST_CASE("python::IJson whole numbers keep 64 bits") {
    using engine::python::getPythonValue;
    using engine::python::setJsonValue;

    SECTION("a Python int that fits in 64 bits round trips exactly") {
        REQUIRE_NO_ERROR(callPython(localfcn()->Error {
            for (const char *text :
                 {"2**31 - 1", "2**31", "-2**31 - 1", "9876543210",
                  "1733200000000", "2**53 + 1", "2**63 - 1", "-2**63",
                  "2**63", "2**64 - 1"}) {
                INFO(text);
                const py::object number = py::eval(text);

                json::Value stored;
                setJsonValue(stored, number);
                CHECK(stored.type() != json::realValue);

                const py::object back = getPythonValue(stored);
                CHECK(py::isinstance<py::int_>(back));
                CHECK(back.equal(number));
            }
            return {};
        }));
    }

    SECTION("a Python int wider than 64 bits is refused, not changed") {
        REQUIRE_NO_ERROR(callPython(localfcn()->Error {
            for (const char *text : {"2**64", "-2**63 - 1", "10**30"}) {
                INFO(text);
                json::Value stored;
                CHECK_THROWS_AS(setJsonValue(stored, py::eval(text)),
                                std::overflow_error);
                CHECK_FALSE(PyErr_Occurred());
            }
            return {};
        }));
    }

    SECTION("whole numbers read from JSON text are ints, reals stay floats") {
        auto parsed = *json::parse(R"({
            "int": 3000000000,
            "negative": -3000000000,
            "exact": 9007199254740993,
            "umax": 18446744073709551615,
            "real": 3e9,
            "realDot": 3000000000.0,
            "huge": 1e20,
            "half": 2.5
        })");

        REQUIRE_NO_ERROR(callPython(localfcn()->Error {
            const auto asInt = [&](const char *key) {
                INFO(key);
                const py::object value = getPythonValue(parsed[key]);
                CHECK(py::isinstance<py::int_>(value));
                return value;
            };
            CHECK(asInt("int").cast<int64_t>() == 3000000000LL);
            CHECK(asInt("negative").cast<int64_t>() == -3000000000LL);
            CHECK(asInt("exact").cast<int64_t>() == 9007199254740993LL);
            CHECK(asInt("umax").cast<uint64_t>() == 18446744073709551615ULL);

            for (const char *key : {"real", "realDot", "huge", "half"}) {
                INFO(key);
                CHECK(py::isinstance<py::float_>(getPythonValue(parsed[key])));
            }

            // A Python float stored by the wrapper stays a float
            json::Value stored;
            setJsonValue(stored, py::float_(3e9));
            CHECK(stored.type() == json::realValue);
            CHECK(py::isinstance<py::float_>(getPythonValue(stored)));
            return {};
        }));
    }

    SECTION("the IJson wrapper keeps them, as Python sees it") {
        REQUIRE_NO_ERROR(callPython(localfcn()->Error {
            py::exec(R"(
import json
from engLib import IJson

numbers = {'order_id': 9876543210, 'ms': 1733200000000, 'max': 2**63 - 1,
           'min': -2**63, 'umax': 2**64 - 1, 'exact': 2**53 + 1, 'small': 7}
j = IJson(numbers)
for key, value in j.toDict().items():
    assert type(value) is int and value == numbers[key], (key, value)
assert j['exact'] == 2**53 + 1 and type(j['exact']) is int, j['exact']

j['size'] = 5_000_000_000
assert j['size'] == 5_000_000_000, j['size']

# The data pipe's json lane builds IJson from the client's parsed bytes
assert IJson(json.loads('{"ts": 1733200000000}'))['ts'] == 1733200000000

holder = IJson({'arr': []})
arr = holder['arr']
arr.append(2**40)
arr.append(1)
assert holder.toDict() == {'arr': [2**40, 1]}, holder.toDict()
assert 2**40 in arr, 'a wide int is found'
assert 1 in arr
assert 2**32 + 1 not in arr, 'a wide int is not truncated to match 1'
assert 2**64 not in arr

floats = IJson({'f': 3e9, 'half': 2.5})
assert type(floats['f']) is float and floats['f'] == 3e9, floats['f']
assert type(floats['half']) is float, floats['half']

for n in (2**64, -2**63 - 1, 10**30):
    try:
        IJson({'n': n})
    except OverflowError as e:
        assert 'out of range' in str(e), str(e)
    else:
        raise AssertionError(f'{n} was stored')
)");
            return {};
        }));
    }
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

# A negative index written as a string, and the largest unsigned index
for index, exc in (('-1', RuntimeError), (4294967295, ValueError), ('-2', RuntimeError)):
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
