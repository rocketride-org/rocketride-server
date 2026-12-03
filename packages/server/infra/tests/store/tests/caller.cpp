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

#include <string>

#include "../store.h"

namespace rocketride::store {

namespace py = pybind11;

namespace {
// The endpoint every section opens its pipes from
const auto CALLER_TASK = R"JSON({
    "config": {
        "service": {
            "filters": ["pipe", "rocketride.null", "bottom"],
            "key": "rocketride.null://Null",
            "name": "Null endpoint",
            "type": "rocketride.null",
            "mode": "source",
            "parameters": {}
        }
    },
    "taskId": "7b2f3e5d-2a1c-4d66-8b4f-1c7e3d8f9a02",
    "nodeId": "1daa8f6b-4e3a-4c2b-9f7d-6a5e4d3c2b10"
})JSON"_json;

//-----------------------------------------------------------------------------
/// @details
///		One caller context, as the server stamps one
//-----------------------------------------------------------------------------
py::dict makeCaller(const char *correlationId, const char *userId) {
    py::dict caller;
    caller["correlationId"] = correlationId;
    caller["userId"] = userId;
    return caller;
}

//-----------------------------------------------------------------------------
/// @details
///		One field of a handle's caller, as text; empty when it has none
//-----------------------------------------------------------------------------
std::string callerField(const py::object &handle, const char *field) {
    const py::object caller = handle.attr("caller");
    if (caller.is_none()) return {};
    return py::cast<std::string>(py::str(caller[field]));
}

//-----------------------------------------------------------------------------
/// @details
///		The name of the exception type a call raised, or empty when it did
///		not raise. Python's own name for it, so a refusal is checked by what
///		node code would actually catch
//-----------------------------------------------------------------------------
template <typename Call>
std::string raisedType(Call &&call) {
    try {
        call();
    } catch (py::error_already_set &e) {
        return py::cast<std::string>(py::str(e.type().attr("__name__")));
    }
    return {};
}
}  // namespace

//-----------------------------------------------------------------------------
// A pipe's caller is the ENGINE's to set, and it sets it inside getPipe():
// from the parent's pipe for a sub-pipe, from the opener's caller= for a new
// tree. There is no setter on the instance API, so node code cannot say who it
// is acting for - and a sub-pipe does not need one, because it inherits.
//
// Everything here is driven through the Python bindings on purpose: the point
// of the change is what is reachable FROM PYTHON, which a C++-only test cannot
// show.
//-----------------------------------------------------------------------------
TEST_CASE("store::bindings::caller") {
    auto task = CALLER_TASK;
    auto config = task["config"];
    auto service = config["service"];
    auto endpoint = IServiceEndpoint::getTargetEndpoint(
        {.jobConfig = task, .taskConfig = config, .serviceConfig = service});
    REQUIRE_NO_ERROR(endpoint);
    REQUIRE_NO_ERROR(endpoint->beginEndpoint(OPEN_MODE::SCAN));

    // The case imports engLib ITSELF, because every py::cast below needs the
    // endpoint type registered, and an embedded module registers its types on
    // its first import rather than when the interpreter starts. Inside the
    // full suite an earlier case has already imported it, which is why this
    // looks unnecessary; run ALONE, nothing had, py::cast handed back an
    // object with no type behind it, and the case died inside
    // PyObject_GetAttrString before it reached a single assertion.
    //
    // A case that passes only after its neighbours have run is a case that
    // fails under a different order, so it does its own setup
    _block() {
        rocketride::python::LockPython lock;
        py::module_::import("engLib");
    }

    SECTION("the opener's caller= is set on a new tree, at creation") {
        std::string correlationId;
        std::string userId;
        const auto python = localfcn()->Error {
            py::object ep =
                py::cast((*endpoint).get(), py::return_value_policy::reference);

            // A new tree: no parent, so the caller is the opener's to name.
            // This is what the server's own data connection does
            py::object pipe = ep.attr("getPipe")(
                py::arg("caller") = makeCaller("cid-open", "u-open"));
            correlationId = callerField(pipe, "correlationId");
            userId = callerField(pipe, "userId");
            ep.attr("putPipe")(pipe);
            return {};
        };
        REQUIRE_NO_ERROR(callPython(python));
        REQUIRE(correlationId == "cid-open");
        REQUIRE(userId == "u-open");
    }

    SECTION("a sub-pipe carries its parent's caller, unasked") {
        std::string correlationId;
        std::string userId;
        bool sameTree = false;
        const auto python = localfcn()->Error {
            py::object ep =
                py::cast((*endpoint).get(), py::return_value_policy::reference);

            py::object parent = ep.attr("getPipe")(
                py::arg("caller") = makeCaller("cid-parent", "u-parent"));

            // Nothing names a caller here, as rocketlib's getPipe() no longer
            // does: the engine carries the parent's across
            py::object child = ep.attr("getPipe")(py::arg("parent") = parent);
            correlationId = callerField(child, "correlationId");
            userId = callerField(child, "userId");
            sameTree = py::cast<uint64_t>(child.attr("traceId"))
                       == py::cast<uint64_t>(parent.attr("traceId"));

            ep.attr("putPipe")(child);
            ep.attr("putPipe")(parent);
            return {};
        };
        REQUIRE_NO_ERROR(callPython(python));
        REQUIRE(correlationId == "cid-parent");
        REQUIRE(userId == "u-parent");
        REQUIRE(sameTree);
    }

    SECTION("naming a caller for a sub-pipe is refused") {
        std::string raised;
        std::string correlationId;
        const auto python = localfcn()->Error {
            py::object ep =
                py::cast((*endpoint).get(), py::return_value_policy::reference);

            py::object parent = ep.attr("getPipe")(
                py::arg("caller") = makeCaller("cid-parent", "u-parent"));

            // A sub-pipe's caller is not the opener's to choose: it already
            // has one, its parent's
            raised = raisedType([&] {
                ep.attr("getPipe")(
                    py::arg("parent") = parent,
                    py::arg("caller") = makeCaller("cid-other", "u-other"));
            });
            correlationId = callerField(parent, "correlationId");
            ep.attr("putPipe")(parent);
            return {};
        };
        REQUIRE_NO_ERROR(callPython(python));
        REQUIRE_FALSE(raised.empty());

        // And the refusal changed nothing about the parent
        REQUIRE(correlationId == "cid-parent");
    }

    SECTION("a caller-less parent is still a parent, so caller= is refused") {
        std::string raised;
        bool childHasNoCaller = false;
        const auto python = localfcn()->Error {
            py::object ep =
                py::cast((*endpoint).get(), py::return_value_policy::reference);

            // A parent with NO caller. The guard used to test the parent's
            // caller rather than whether a parent was given, so this one
            // walked past it and the explicit caller was stamped on a child
            // inside the parent's tree - the forged-caller-in-a-tree case
            // this argument exists to refuse
            py::object parent = ep.attr("getPipe")();
            REQUIRE(parent.attr("caller").is_none());

            raised = raisedType([&] {
                ep.attr("getPipe")(
                    py::arg("parent") = parent,
                    py::arg("caller") = makeCaller("cid-forged", "u-forged"));
            });

            // And a child of a caller-less parent simply has no caller
            py::object child = ep.attr("getPipe")(py::arg("parent") = parent);
            childHasNoCaller = child.attr("caller").is_none();

            ep.attr("putPipe")(child);
            ep.attr("putPipe")(parent);
            return {};
        };
        REQUIRE_NO_ERROR(callPython(python));
        REQUIRE_FALSE(raised.empty());
        REQUIRE(childHasNoCaller);
    }

    SECTION("a caller= the engine cannot read gives the pipe back") {
        std::string raised;
        uint64_t firstId = 0;
        uint64_t afterId = 0;
        const auto python = localfcn()->Error {
            py::object ep =
                py::cast((*endpoint).get(), py::return_value_policy::reference);

            // Which slot the endpoint hands out when nothing is held
            py::object first = ep.attr("getPipe")();
            firstId = py::cast<uint64_t>(first.attr("pipeId"));
            ep.attr("putPipe")(first);

            // A correlationId pybind cannot convert to std::string, so
            // setCaller throws AFTER the pipe has been taken. Without the
            // guard the slot stayed busy for ever and each such call cost
            // the endpoint a pipe
            raised = raisedType([&] {
                ep.attr("getPipe")(py::arg("caller") =
                                       py::eval("{\"correlationId\": \"\\ud800\"}"));
            });

            // The same slot comes back, so nothing was lost to the failure
            py::object again = ep.attr("getPipe")();
            afterId = py::cast<uint64_t>(again.attr("pipeId"));
            ep.attr("putPipe")(again);
            return {};
        };
        REQUIRE_NO_ERROR(callPython(python));
        REQUIRE_FALSE(raised.empty());
        REQUIRE(afterId == firstId);
    }

    SECTION("node code cannot set a pipe's caller") {
        std::string raised;
        std::string correlationId;
        const auto python = localfcn()->Error {
            py::object ep =
                py::cast((*endpoint).get(), py::return_value_policy::reference);
            py::object pipe = ep.attr("getPipe")(
                py::arg("caller") = makeCaller("cid-open", "u-open"));

            // The write a node would make. AttributeError is what the handle
            // raises for a member with no setter, so it is what node code
            // sees
            raised = raisedType([&] {
                pipe.attr("caller") = makeCaller("cid-forged", "u-forged");
            });

            // Unchanged by the attempt
            correlationId = callerField(pipe, "correlationId");
            ep.attr("putPipe")(pipe);
            return {};
        };
        REQUIRE_NO_ERROR(callPython(python));
        REQUIRE(raised == "AttributeError");
        REQUIRE(correlationId == "cid-open");
    }

    REQUIRE_NO_ERROR(endpoint->endEndpoint());
}

}  // namespace rocketride::store
