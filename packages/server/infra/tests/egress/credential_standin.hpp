// =============================================================================
// MIT License
//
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

#pragma once

//-----------------------------------------------------------------------------
// A stand-in SERVER for the credential call, for the C++ tests: infra_tests, and
// engine_tests, which hosts the C++ node libraries.
//
// A C++ node asks the server for its connection with
// egress::credentialFields, which sends credential.get out through
// rocketlib's own door - the real path, in the real process, with the GIL
// held around the send. There is no server in a test, so this installs the
// SERVER END of that door: rocketlib.doors.setNodeChannel, answering in
// exactly the shapes the platform's handler uses.
//
//     {type, fields}                           served
//     "credential.get: <code>: <sentence>"     refused, as a DoorError
//
// The shapes matter more than the mechanism. A stand-in that invented its
// own reply would let a node pass here and fail against the real server, so
// the reply is {type, fields} and nothing else, and a refusal is the one
// sentence form the engine parses a code out of. Anything that is not that
// shape must read as "could not ask" rather than "was refused".
//
// It records every request so a case can assert WHO asked: the node, the
// scopes, and whether a binding rode with it - a fetch from a client built
// in beginEndpoint names no binding, and the member is absent rather than
// empty, which is how the server tells engine-level work apart.
//
//     test::CredentialStandIn served{{{"azure_blob", fields}}};
//     ...
//     REQUIRE(served.asked().size() == 1);
//     REQUIRE(served.asked()[0].type == "azure_blob");
//     REQUIRE_FALSE(served.asked()[0].hasBinding);
//
// The door is removed when the object dies, so one case cannot leave a
// channel installed for the next.
//-----------------------------------------------------------------------------

#include <cstdlib>
#include <map>
#include <string>
#include <vector>

namespace rocketride::test {

namespace py = pybind11;

//-------------------------------------------------------------------------
/// One credential.get the node sent, as the server saw it
//-------------------------------------------------------------------------
//-------------------------------------------------------------------------
/// @details
///		Sets HTTPS_PROXY, HTTP_PROXY and ALL_PROXY for its lifetime, as an
///		engine's environment may have them (pointing at a trap), and puts
///		back what was there.
///
///		A node that talks to its provider itself needs no proxy variable
///		set for it, so this is only for the cases whose SUBJECT is that
///		the node's transport ignores them. Shared, because both node
///		suites need the same trap
//-------------------------------------------------------------------------
class EnvironmentProxy {
public:
    explicit EnvironmentProxy(const Text &url) {
        for (const auto *name : Names) {
            const auto *was = std::getenv(name);
            m_saved.emplace_back(name, was ? std::optional<Text>{Text{was}}
                                           : std::optional<Text>{});
            set(name, url.c_str());
        }
    }

    ~EnvironmentProxy() {
        // IN REVERSE, because Windows reads a variable's name without
        // case: HTTPS_PROXY and https_proxy are ONE variable there, so
        // the second save recorded the trap this object had just set as
        // that name's "original". Restoring forward then put the trap
        // back and left it for every later case in the binary; restoring
        // in reverse ends with the value saved FIRST, which is the real one
        for (auto it = m_saved.rbegin(); it != m_saved.rend(); ++it)
            set(it->first.c_str(),
                it->second ? it->second->c_str() : nullptr);
    }

    EnvironmentProxy(const EnvironmentProxy &) = delete;
    EnvironmentProxy &operator=(const EnvironmentProxy &) = delete;

private:
    static constexpr const char *Names[] = {
        "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy"};

    static void set(const char *name, const char *value) {
#if ROCKETRIDE_PLAT_WIN
        _putenv_s(name, value ? value : "");
#else
        if (value)
            ::setenv(name, value, 1);
        else
            ::unsetenv(name);
#endif
    }

    std::vector<std::pair<Text, std::optional<Text>>> m_saved;
};

struct CredentialAsk {
    /// The credential type asked for
    std::string type;
    /// The node the ENGINE named, never anything node code passed
    std::string node;
    /// The scopes asked for, in the order they arrived
    std::vector<std::string> scopes;
    /// Whether a binding rode with it (correlationId PRESENT, not empty)
    bool hasBinding = false;

    /// The binding it named, when it named one: the VALUE, because the
    /// server resolves a control by the exact id and an engine sending
    /// the wrong one would pass a test that only asked whether one was
    /// there at all
    std::string binding;
};

//-------------------------------------------------------------------------
/// @details
///		The server end of the credential door, for one case
//-------------------------------------------------------------------------
class CredentialStandIn {
public:
    //-----------------------------------------------------------------
    /// @details
    ///		Install a door that serves these fields
    ///	@param[in]	served
    ///		Credential type -> the fields to answer with. A type that is
    ///		not here is REFUSED with the server's own code for it,
    ///		`unavailable`, because that is what the platform sends when
    ///		the node has no connection of this type in this run
    //-----------------------------------------------------------------
    //-----------------------------------------------------------------
    /// @details
    ///		Serve only a request that NAMES A BINDING, as the platform's
    ///		handler does on a shared engine: it cannot resolve a control
    ///		from engine-level work when the engine holds more than one, so
    ///		it answers no_binding. A test sets this to prove that the
    ///		engine sends the binding when one is current - with it, the
    ///		fetch is served; without, refused
    //-----------------------------------------------------------------
    void requireBinding(bool required) noexcept { m_needBinding = required; }

    //-----------------------------------------------------------------
    /// A REPLY THE NODE CANNOT USE. The server is trusted to answer in
    /// its own shape, so a node reading one it does not expect must
    /// still fail closed rather than build a client from nothing
    //-----------------------------------------------------------------
    enum class Shape {
        Whole,         ///< The fields, as the server sends them
        NoFields,      ///< A body with no `fields` member at all
        FieldsNotDict, ///< `fields` is a string
        EmptyFields,   ///< `fields` is there and holds nothing
        WrongTypes,    ///< Every field is a number
    };

    void shape(Shape shape) noexcept { m_shape = shape; }

    explicit CredentialStandIn(std::map<std::string, json::Value> served)
        : m_served(std::move(served)) {
        rocketride::python::LockPython lock;
        py::object doors = py::module_::import("rocketlib").attr("doors");
        m_doors = doors;
        doors.attr("setNodeChannel")(py::cpp_function(
            [this](const std::string &command, const py::dict &arguments,
                   const py::object &) -> py::tuple {
                return answer(command, arguments);
            }));
    }

    ~CredentialStandIn() {
        if (!m_doors) return;
        try {
            rocketride::python::LockPython lock;
            m_doors.attr("setNodeChannel")(py::none());
            m_doors = {};
        } catch (...) {
            // Going anyway; a test's teardown is not the place to throw
        }
    }

    CredentialStandIn(const CredentialStandIn &) = delete;
    CredentialStandIn &operator=(const CredentialStandIn &) = delete;

    /// Every request, in order
    const std::vector<CredentialAsk> &asked() const noexcept { return m_asked; }

private:
    //-----------------------------------------------------------------
    /// @details
    ///		Answer one request, or refuse it in the server's own words.
    ///		Called with the GIL held, on the node's own thread
    //-----------------------------------------------------------------
    py::tuple answer(const std::string &command, const py::dict &arguments) {
        // Only the credential door is stood in for. Anything else is "no
        // such command", as the real channel answers it
        if (command != "credential.get")
            throw py::value_error("command not allowed: " + command);

        CredentialAsk ask;
        if (arguments.contains("type"))
            ask.type = py::cast<std::string>(arguments["type"]);
        if (arguments.contains("node"))
            ask.node = py::cast<std::string>(arguments["node"]);
        // PRESENT, not non-empty: engine-level work leaves it out entirely
        ask.hasBinding = arguments.contains("correlationId");
        if (ask.hasBinding)
            ask.binding = py::cast<std::string>(arguments["correlationId"]);
        if (arguments.contains("scopes"))
            for (const auto &scope : arguments["scopes"])
                ask.scopes.push_back(py::cast<std::string>(scope));
        m_asked.push_back(ask);

        // A shared engine's server cannot resolve a control for a fetch
        // that names no binding, and answers no_binding. Simulated here so
        // the engine's half - sending it when one is current - is provable
        if (m_needBinding && !ask.hasBinding) {
            const py::object doorError = m_doors.attr("DoorError");
            PyErr_SetObject(doorError.ptr(),
                            py::str("credential.get: no_binding: the request "
                                    "names no binding this engine knows")
                                .ptr());
            throw py::error_already_set();
        }

        const auto found = m_served.find(ask.type);
        if (found == m_served.end()) {
            // The server's own code and sentence, so a node branching on
            // the code branches the same way here as in a real engine
            const py::object doorError = m_doors.attr("DoorError");
            PyErr_SetObject(doorError.ptr(),
                            py::str("credential.get: unavailable: the node "
                                    "has no connection of this type in this "
                                    "run")
                                .ptr());
            throw py::error_already_set();
        }

        py::dict body;
        body["type"] = ask.type;

        // A SHAPE THE NODE MAY NOT EXPECT, where a case asks for one
        switch (m_shape) {
            case Shape::NoFields:
                // Nothing but the type: the node has no fields to read
                return py::make_tuple(std::move(body), py::none());
            case Shape::FieldsNotDict:
                body["fields"] = py::str("endpoint=https://example.invalid");
                return py::make_tuple(std::move(body), py::none());
            case Shape::EmptyFields:
                body["fields"] = py::dict();
                return py::make_tuple(std::move(body), py::none());
            case Shape::WrongTypes: {
                py::dict wrong;
                for (const auto &member : found->second.getMemberNames())
                    wrong[py::str(member)] = py::int_(7);
                body["fields"] = std::move(wrong);
                return py::make_tuple(std::move(body), py::none());
            }
            case Shape::Whole:
                break;
        }

        body["fields"] = rocketride::python::pyjson::jsonToDict(found->second);
        return py::make_tuple(std::move(body), py::none());
    }

    std::map<std::string, json::Value> m_served;
    Shape m_shape = Shape::Whole;
    bool m_needBinding = false;
    std::vector<CredentialAsk> m_asked;
    py::object m_doors;
};

}  // namespace rocketride::test
