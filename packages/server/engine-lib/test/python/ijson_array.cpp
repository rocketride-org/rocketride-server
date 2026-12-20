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
