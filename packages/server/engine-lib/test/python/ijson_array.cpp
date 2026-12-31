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

//-----------------------------------------------------------------------------
// AN IJSON BUILT FROM A LIST IS A JSON ARRAY.
//
// The binding registers py::init<py::list>(), and the json lane builds its
// value with IJson(parsed) whatever the document's top level is. Without a
// list constructor of its own, the list would reach IJson(const py::dict &)
// through py::dict's converting constructor, which runs dict(list) in Python:
//
//   - []                      would become {}, an empty OBJECT;
//   - [["a", 1], ["a", 2]]    would become {"a": 2}, losing a pair;
//   - [{"a": 1}, {"a": 2}]    would raise, as an object is not a pair.
//
// Each section builds its IJson through the Python type, the way node code
// and the implicit list conversion do, and asserts the STORED json type as
// well as what Python reads back: a value that only looks like a list to
// Python could still be an object underneath
//-----------------------------------------------------------------------------
TEST_CASE("python::IJson built from a list is an array") {
    engine::python::LockPython lock;
    // The IJson python type is registered inside engLib's module body and
    // nothing in this binary's startup imports it
    py::module_::import("engLib");

    // Builds an IJson through the registered Python type, as IJson(x) does
    const auto build = [](const py::object &from) {
        return py::type::of<engine::python::IJson>()(from);
    };

    // The json::Value an IJson built above wraps
    const auto stored = [](py::object &wrapped) -> json::Value & {
        return *wrapped.cast<engine::python::IJson &>().getJsonValue();
    };

    SECTION("an empty list is an empty ARRAY, not an empty object") {
        py::object wrapped = build(py::list());

        REQUIRE(stored(wrapped).isArray());
        REQUIRE(stored(wrapped).size() == 0u);
        REQUIRE(py::len(wrapped) == 0u);
        REQUIRE(py::isinstance<py::list>(wrapped.attr("toDict")()));
    }

    SECTION("a list of pairs keeps every pair, repeated keys and all") {
        // Each pair a list, as json.loads makes it: setJsonValue takes a list
        // and refuses a tuple
        py::list pairs, first, second;
        first.append("a");
        first.append(1);
        second.append("a");
        second.append(2);
        pairs.append(first);
        pairs.append(second);
        py::object wrapped = build(pairs);

        // Two elements, each itself an array of two: dict(list) would make
        // this a one-key object holding only the last value
        auto &value = stored(wrapped);
        REQUIRE(value.isArray());
        REQUIRE(value.size() == 2u);
        REQUIRE(value[0u].isArray());
        REQUIRE(value[0u][0u].asString() == "a");
        REQUIRE(value[0u][1u].asInt() == 1);
        REQUIRE(value[1u][0u].asString() == "a");
        REQUIRE(value[1u][1u].asInt() == 2);
    }

    SECTION("a list of objects is an array of objects") {
        py::list objects;
        py::dict first, second;
        first["a"] = 1;
        second["a"] = 2;
        objects.append(first);
        objects.append(second);

        // dict(list) would raise here, so the build itself is the first check
        py::object wrapped;
        REQUIRE_NOTHROW(wrapped = build(objects));

        auto &value = stored(wrapped);
        REQUIRE(value.isArray());
        REQUIRE(value.size() == 2u);
        REQUIRE(value[0u].isObject());
        REQUIRE(value[0u]["a"].asInt() == 1);
        REQUIRE(value[1u].isObject());
        REQUIRE(value[1u]["a"].asInt() == 2);
    }

    SECTION("a dict is still an object") {
        py::dict members;
        members["k"] = 1;
        py::object wrapped = build(members);

        REQUIRE(stored(wrapped).isObject());
        REQUIRE(stored(wrapped)["k"].asInt() == 1);
    }
}

//-----------------------------------------------------------------------------
// A TOP-LEVEL ARRAY ROUND-TRIPS through every accessor a node reads it with:
// len, indexing, iteration, `in`, toDict, str and assignment at the end.
//
// The checks are Python asserts: a failed one comes back from callPython as
// an Error, which REQUIRE_NO_ERROR reports with the assert's own message
//-----------------------------------------------------------------------------
TEST_CASE("python::IJson top-level array round-trips through its accessors") {
    REQUIRE_NO_ERROR(callPython(localfcn()->Error {
        py::exec(R"(
import json
from engLib import IJson

# Empty: no keys, nothing to walk, and it reads back as an empty list
empty = IJson([])
assert len(empty) == 0, len(empty)
assert list(iter(empty)) == [], list(iter(empty))
assert empty.toDict() == [], empty.toDict()
assert json.loads(str(empty)) == [], str(empty)

# Objects: each element is reachable by index and by iteration, and is an
# object in its own right
rows = IJson([{'a': 1}, {'a': 2}])
assert len(rows) == 2, len(rows)
assert rows[0]['a'] == 1 and rows[1]['a'] == 2
assert [row['a'] for row in rows] == [1, 2]
# Its iterator is its own iterator: iter() of it is it, and a walk over it
# goes on from where next() left it
walk = iter(rows)
assert iter(walk) is walk
assert next(walk)['a'] == 1
assert [row['a'] for row in walk] == [2]
assert rows.toDict() == [{'a': 1}, {'a': 2}], rows.toDict()
assert json.loads(str(rows)) == [{'a': 1}, {'a': 2}], str(rows)

# Pairs keep both entries with the same first item
pairs = IJson([['a', 1], ['a', 2]])
assert pairs.toDict() == [['a', 1], ['a', 2]], pairs.toDict()

# Scalars of every json kind keep their kind
mixed = IJson([1, 'x', True, None, 2.5])
assert mixed.toDict() == [1, 'x', True, None, 2.5], mixed.toDict()
assert 1 in mixed and 'x' in mixed

# Assignment at size() appends, as it does for a nested array
grow = IJson([1, 2])
grow[2] = 3
assert grow.toDict() == [1, 2, 3], grow.toDict()

# A list nested in a dict was always an array; it still is
nested = IJson({'k': []})
assert nested.toDict() == {'k': []}, nested.toDict()
)");
        return {};
    }));
}

TEST_CASE("python::IJson remove and insert refuse wrapped or out-of-range indices") {
    REQUIRE_NO_ERROR(callPython(localfcn()->Error {
        py::exec(R"(
from engLib import IJson

def assert_oob(fn):
    try:
        fn()
    except ValueError as e:
        assert 'list index out of range' in str(e), str(e)
    else:
        raise AssertionError('expected ValueError: list index out of range')

for bad in (-1, -(2**64), 3, 2**32 - 1, 2**32, 2**32 + 1, 2**33 + 2, 2**64 - 1, 2**64):
    j = IJson([10, 20, 30])
    assert_oob(lambda b=bad: j.remove(b))
    assert j.toDict() == [10, 20, 30], (bad, j.toDict())

for bad in (-1, -(2**64), 3, 2**32 - 1, 2**32, 2**32 + 1, 2**33 + 2, 2**64 - 1, 2**64):
    j = IJson([10, 20])
    assert_oob(lambda b=bad: j.insert(b, 'y'))
    assert j.toDict() == [10, 20], (bad, j.toDict())

# Valid insert at 0 and size() still work
j = IJson([10, 20])
j.insert(0, 5)
j.insert(3, 30)
assert j.toDict() == [5, 10, 20, 30], j.toDict()

# contains must not truncate or leak OverflowError on large ints
c = IJson([1])
assert 1 in c
for big in (2**32 + 1, 2**100, -(2**100)):
    assert big not in c, big
)");

        // Null stays null when insert index is out of range; 0 promotes it to an array
        json::Value nullVal;
        py::object wrapped = py::cast(engine::python::IJson(&nullVal));
        REQUIRE_THROWS_AS(wrapped.attr("insert")(py::int_(uint64_t{1} << 32), "y"),
                          py::error_already_set);
        REQUIRE(nullVal.isNull());
        wrapped.attr("insert")(0, "ok");
        REQUIRE(nullVal.isArray());
        REQUIRE(nullVal.size() == 1u);
        return {};
    }));
}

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
assert 2**64 not in arr
assert True in arr, 'a bool still matches 1'
assert -1 not in arr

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

// Converting the value runs the __str__ of its keys, which can remove items
// from this very array. The index was in range before that and is not after
// it: the insert is refused, it does not fill the gap with nulls
TEST_CASE("python::IJson insert refuses an index its value's conversion put out of range") {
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

TEST_CASE("python::pyjson nested lists convert without quadratic deep-copy") {
    engine::python::LockPython lock;

    constexpr size_t depth = 800;
    constexpr json::ArrayIndex leafSize = 20000;

    py::list leaf;
    for (json::ArrayIndex i = 0; i < leafSize; ++i) leaf.append("x");

    py::object nestedList = leaf;
    py::object nestedDict = leaf;
    for (size_t d = 0; d < depth; ++d) {
        py::list listWrap;
        listWrap.append(nestedList);
        nestedList = listWrap;

        py::dict dictWrap;
        dictWrap["a"] = nestedDict;
        nestedDict = dictWrap;
    }

    auto dictStart = std::chrono::steady_clock::now();
    json::Value dictJson = engine::python::pyjson::dictToJson(nestedDict);
    auto dictUs = std::chrono::duration_cast<std::chrono::microseconds>(
                      std::chrono::steady_clock::now() - dictStart)
                      .count();

    auto listStart = std::chrono::steady_clock::now();
    json::Value converted = engine::python::pyjson::dictToJson(nestedList);
    auto listUs = std::chrono::duration_cast<std::chrono::microseconds>(
                      std::chrono::steady_clock::now() - listStart)
                      .count();

    REQUIRE(dictJson.isObject());
    const json::Value *node = &converted;
    for (size_t d = 0; d < depth; ++d) {
        REQUIRE(node->isArray());
        REQUIRE(node->size() == 1u);
        node = &(*node)[0u];
    }
    REQUIRE(node->isArray());
    REQUIRE(node->size() == leafSize);
    REQUIRE((*node)[0u].asString() == "x");
    REQUIRE((*node)[leafSize - 1].asString() == "x");
    // Buggy O(D*L) deep-copy was >60x slower than nested dicts; fixed is ~1x
    REQUIRE(listUs < std::max<int64_t>(dictUs * 10, 50000));
}

TEST_CASE("python::pyjson and IJson handle integers across int64, uint64, and double") {
    engine::python::LockPython lock;
    py::module_::import("engLib");

    const auto evalPy = [](const char *expr) { return py::eval(expr); };

    SECTION("pyjson::dictToJson and jsonToDict cover boundaries and double fallback") {
        // Signed int64 range stays intValue
        for (const char *expr : {"-1", "-(2**63)", "2**63 - 1"}) {
            py::object src = evalPy(expr);
            json::Value j = engine::python::pyjson::dictToJson(src);
            REQUIRE(j.type() == json::intValue);
            py::object back = engine::python::pyjson::jsonToDict(j);
            REQUIRE(py::isinstance<py::int_>(back));
            REQUIRE(back.equal(src));
        }

        // Unsigned top half [2^63, 2^64 - 1] stays uintValue
        for (const char *expr : {"2**63", "10**19", "2**64 - 1"}) {
            py::object src = evalPy(expr);
            json::Value j = engine::python::pyjson::dictToJson(src);
            REQUIRE(j.type() == json::uintValue);
            py::object back = engine::python::pyjson::jsonToDict(j);
            REQUIRE(py::isinstance<py::int_>(back));
            REQUIRE(back.equal(src));
        }

        // Outside 64-bit integer range falls back to realValue (double)
        for (const char *expr : {"10**20", "-10**20", "-(2**63) - 1", "2**64"}) {
            py::object src = evalPy(expr);
            json::Value j = engine::python::pyjson::dictToJson(src);
            REQUIRE(j.type() == json::realValue);
            REQUIRE(j.asDouble() == py::float_(src).cast<double>());
        }

        // Beyond IEEE-754 double raises Python OverflowError (not raw cast error)
        py::object huge = evalPy("10**400");
        bool raisedOverflow = false;
        try {
            (void)engine::python::pyjson::dictToJson(huge);
        } catch (py::error_already_set &e) {
            raisedOverflow = e.matches(PyExc_OverflowError);
        }
        REQUIRE(raisedOverflow);
    }

    SECTION("pyjson::updateJsonValues accepts uint64 and double-fallback ints") {
        json::Value doc(json::objectValue);
        doc["u"] = 0;
        doc["big"] = 0;
        py::dict patch;
        patch["u"] = evalPy("10**19");
        patch["big"] = evalPy("10**20");
        engine::python::pyjson::updateJsonValues(doc, patch);
        REQUIRE(doc["u"].type() == json::uintValue);
        REQUIRE(doc["u"].asUInt64() == 10000000000000000000ULL);
        REQUIRE(doc["big"].type() == json::realValue);
        REQUIRE(doc["big"].asDouble() == 1e20);
    }

    SECTION("IJson matches pyjson across int64, uint64, double fallback, and overflow") {
        const auto build = [](const py::object &from) {
            return py::type::of<engine::python::IJson>()(from);
        };
        const auto stored = [](py::object &wrapped) -> json::Value & {
            return *wrapped.cast<engine::python::IJson &>().getJsonValue();
        };

        py::dict d;
        d["neg1"] = evalPy("-1");
        d["i64_min"] = evalPy("-(2**63)");
        d["i64_max"] = evalPy("2**63 - 1");
        d["u64_min"] = evalPy("2**63");
        d["u64_1e19"] = evalPy("10**19");
        d["u64_max"] = evalPy("2**64 - 1");
        d["big_pos"] = evalPy("10**20");
        d["big_neg"] = evalPy("-10**20");
        d["below_i64"] = evalPy("-(2**63) - 2048");

        py::object wrapped = build(d);
        json::Value &val = stored(wrapped);
        REQUIRE(val["neg1"].type() == json::intValue);
        REQUIRE(val["neg1"].asInt64() == -1);
        REQUIRE(val["i64_min"].type() == json::intValue);
        REQUIRE(val["i64_max"].type() == json::intValue);
        REQUIRE(val["u64_min"].type() == json::uintValue);
        REQUIRE(val["u64_1e19"].type() == json::uintValue);
        REQUIRE(val["u64_max"].type() == json::uintValue);
        REQUIRE(val["big_pos"].type() == json::realValue);
        REQUIRE(val["big_pos"].asDouble() == 1e20);
        REQUIRE(val["big_neg"].type() == json::realValue);
        REQUIRE(val["big_neg"].asDouble() == -1e20);
        REQUIRE(val["below_i64"].type() == json::realValue);
        REQUIRE(val["below_i64"].asDouble() == -9223372036854777856.0);

        py::dict hugeDict;
        hugeDict["huge"] = evalPy("10**400");
        bool raisedOverflow = false;
        try {
            (void)build(hugeDict);
        } catch (py::error_already_set &e) {
            raisedOverflow = e.matches(PyExc_OverflowError);
        }
        REQUIRE(raisedOverflow);
    }

    SECTION("IJson refuses a whole number a double would change, pyjson rounds it") {
        // Two order ids 1 apart past 64 bits came back from the json lane as
        // one rounded number. IJson keeps a double only when it is the number
        const auto overflows = [](const auto &call) {
            try {
                call();
            } catch (py::error_already_set &e) {
                return e.matches(PyExc_OverflowError);
            }
            return false;
        };
        for (const char *expr : {"2**64 + 1", "12345678901234567890123",
                                 "-(2**63) - 1", "-(2**64) - 1", "10**30"}) {
            py::dict one;
            one["n"] = evalPy(expr);
            std::string message;
            try {
                (void)py::type::of<engine::python::IJson>()(one);
            } catch (py::error_already_set &e) {
                REQUIRE(e.matches(PyExc_OverflowError));
                message = py::str(e.value()).cast<std::string>();
            }
            REQUIRE(message.find("send it as a string") != std::string::npos);
            REQUIRE(message.find(
                        py::str(evalPy(expr)).cast<std::string>().substr(0, 8)) ==
                    std::string::npos);

            // Appended or assigned, the same
            py::object array = py::type::of<engine::python::IJson>()(py::list());
            REQUIRE(overflows([&] { array.attr("append")(evalPy(expr)); }));
            py::object object = py::type::of<engine::python::IJson>()(py::dict());
            REQUIRE(overflows(
                [&] { object.attr("__setitem__")("n", evalPy(expr)); }));

            // pyjson::dictToJson feeds traces and keeps rounding
            REQUIRE(engine::python::pyjson::dictToJson(evalPy(expr)).type() ==
                    json::realValue);
        }

        // A double that is the number itself is kept, at any size
        for (const char *expr : {"2**64", "-(2**64)", "2**200", "10**22"}) {
            py::dict one;
            one["n"] = evalPy(expr);
            py::object wrapped = py::type::of<engine::python::IJson>()(one);
            json::Value &val =
                *wrapped.cast<engine::python::IJson &>().getJsonValue();
            REQUIRE(val["n"].type() == json::realValue);
            REQUIRE(py::float_(val["n"].asDouble()).equal(evalPy(expr)));
        }
    }
}

TEST_CASE("python::pyjson and IJson preserve embedded NUL bytes") {
    engine::python::LockPython lock;
    py::module_::import("engLib");

    const std::string multiNul("a\0b\0\0c", 6);
    const std::string onlyNul("\0", 1);
    const std::string nulKey("k\0ey", 4);

    SECTION("pyjson::dictToJson, jsonToDict, and updateJsonValues") {
        py::dict src;
        src[py::str(nulKey.data(), nulKey.size())] =
            py::str(multiNul.data(), multiNul.size());
        src["only"] = py::str(onlyNul.data(), onlyNul.size());

        json::Value j = engine::python::pyjson::dictToJson(src);
        REQUIRE(j.isObject());
        REQUIRE(j[Text(nulKey)].asString().size() == multiNul.size());
        REQUIRE(std::memcmp(j[Text(nulKey)].asString().data(), multiNul.data(),
                            multiNul.size()) == 0);
        REQUIRE(j["only"].asString().size() == 1u);
        REQUIRE(j["only"].asString()[0] == '\0');

        py::object back = engine::python::pyjson::jsonToDict(j);
        REQUIRE(py::isinstance<py::dict>(back));
        py::dict backDict = back.cast<py::dict>();
        py::str pyNulKey(nulKey.data(), nulKey.size());
        REQUIRE(backDict.contains(pyNulKey));
        REQUIRE(backDict[pyNulKey].cast<std::string>() == multiNul);
        REQUIRE(backDict["only"].cast<std::string>() == onlyNul);

        json::Value target(json::objectValue);
        target["s"] = "";
        py::dict patch;
        patch["s"] = py::str(multiNul.data(), multiNul.size());
        engine::python::pyjson::updateJsonValues(target, patch);
        REQUIRE(target["s"].asString().size() == multiNul.size());
        REQUIRE(std::memcmp(target["s"].asString().data(), multiNul.data(),
                            multiNul.size()) == 0);
    }

    SECTION("IJson and Text caster preserve embedded NUL bytes") {
        py::str pyMulti(multiNul.data(), multiNul.size());
        py::str pyOnly(onlyNul.data(), onlyNul.size());
        py::str pyKey(nulKey.data(), nulKey.size());

        py::dict d;
        d["k"] = "prefix";
        d[pyKey] = pyMulti;
        d["only"] = pyOnly;
        py::list arr;
        arr.append(pyMulti);
        d["arr"] = arr;

        py::object wrapped = py::type::of<engine::python::IJson>()(d);
        REQUIRE(wrapped[pyKey].cast<std::string>() == multiNul);
        REQUIRE(wrapped["only"].cast<std::string>() == onlyNul);

        py::dict asDict = wrapped.attr("toDict")().cast<py::dict>();
        REQUIRE(asDict[pyKey].cast<std::string>() == multiNul);
        REQUIRE(asDict["only"].cast<std::string>() == onlyNul);

        // keys(), values(), items(), dir(), iter(), and array `in` must preserve NULs
        py::list keys = wrapped.attr("keys")();
        REQUIRE(keys.contains(pyKey));
        py::list vals = wrapped.attr("values")();
        REQUIRE(vals.contains(pyMulti));
        REQUIRE(vals.contains(py::str("prefix")));
        py::list iterKeys(py::iter(wrapped));
        REQUIRE(iterKeys.contains(pyKey));
        py::list dirKeys = wrapped.attr("__dir__")();
        std::string quotedNulKey = "'" + nulKey + "'";
        REQUIRE(dirKeys.contains(
            py::str(quotedNulKey.data(), quotedNulKey.size())));
        py::list items = wrapped.attr("items")();
        bool foundNulItem = false;
        for (const auto &entry : items) {
            py::tuple tup = entry.cast<py::tuple>();
            if (tup[0].cast<std::string>() == nulKey) {
                REQUIRE(tup[1].cast<std::string>() == multiNul);
                foundNulItem = true;
            }
        }
        REQUIRE(foundNulItem);
        REQUIRE(wrapped["arr"].contains(pyMulti));
        REQUIRE_FALSE(wrapped["arr"].contains(py::str("a")));

        // Deleting a NUL-containing key must remove only that key, not prefix "k"
        wrapped.attr("__delitem__")(pyKey);
        REQUIRE_FALSE(wrapped.contains(pyKey));
        REQUIRE(wrapped.contains(py::str("k")));
        REQUIRE(wrapped["k"].cast<std::string>() == "prefix");

        // type_caster<Text> preserves NULs in both directions
        Text txt(multiNul);
        py::object castPy = py::cast(txt);
        REQUIRE(castPy.cast<std::string>() == multiNul);
        Text roundTripped = castPy.cast<Text>();
        REQUIRE(roundTripped.size() == multiNul.size());
        REQUIRE(std::memcmp(roundTripped.data(), multiNul.data(),
                            multiNul.size()) == 0);
    }
}
