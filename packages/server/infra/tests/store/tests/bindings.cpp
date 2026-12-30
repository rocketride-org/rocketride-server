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

#include <algorithm>
#include <atomic>
#include <chrono>
#include <set>
#include <string>
#include <thread>

#include "../store.h"

namespace rocketride::store {

//-----------------------------------------------------------------------------
// A monitor that records every `>DBG` line the engine emits. The emission gate
// also requires an app monitor, so this one claims to be one.
//-----------------------------------------------------------------------------
namespace {
class CaptureMonitor : public rocketride::monitor::TestConsole {
public:
    using TestConsole::TestConsole;

    std::vector<std::string> lines;

    void other(TextView key, TextView param) noexcept override {
        if (key == "DBG"_tv)
            lines.push_back(std::string(param.data(), param.length()));
    }

    bool isAppMonitor() noexcept override { return true; }
};

// Splits a `>DBG` line into its '*'-separated fields
std::vector<std::string> fields(const std::string &line) {
    std::vector<std::string> out;
    size_t start = 0;
    for (int i = 0; i < 4; i++) {
        auto pos = line.find('*', start);
        out.push_back(line.substr(start, pos - start));
        start = pos + 1;
    }
    out.push_back(line.substr(start));  // the trace json may hold '*'
    return out;
}
}  // namespace

//-----------------------------------------------------------------------------
// getPipe() hands out BINDINGS: a traceId (minted, or the live tree it joins)
// and a trace level that the pipe's own gates read. One engine serves a NONE
// and a FULL binding side by side and only the FULL one speaks.
//-----------------------------------------------------------------------------
TEST_CASE("store::bindings") {
    test::IFilterTest test({"pipe", "rocketride.null", "bottom"});
    REQUIRE_NO_ERROR(test.connect());

    // Reach the endpoint the way a native source does
    auto first = test.getPipe();
    REQUIRE_NO_ERROR(first);
    auto endpoint = (*first)->endpoint;
    REQUIRE_NO_ERROR(test.putPipe(*first));

    SECTION("the caller's correlationId is the pipe's binding, current in its scope, cleared by putPipe (R396)") {
        // The chain Binder::callMethods runs: the opener sets the caller (the
        // instance API's setter, IPipe::setCaller), the pipe holds its
        // binding, the dispatch makes it current (BindingScope from
        // pipe->binding()), and putPipe clears it
        const std::string id = "0123456789abcdef0123456789abcdef";
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);
        REQUIRE(!(*pipe)->binding());
        {
            rocketride::python::LockPython lock;
            pybind11::dict caller;
            caller["correlationId"] = id;
            caller["controlId"] = "control-a";
            (*pipe)->setCaller(caller);
        }
        REQUIRE((*pipe)->binding());
        REQUIRE(*(*pipe)->binding() == Text{id});
        {
            egress::BindingScope scope{(*pipe)->binding()};
            REQUIRE(egress::currentBinding() == Text{id});
        }
        // The scope ended: engine-level work again, which names none
        REQUIRE(egress::currentBinding().empty());

        // A frozen Caller's attribute reads the same; no text there is none
        {
            rocketride::python::LockPython lock;
            auto frozen = pybind11::module_::import("types").attr("SimpleNamespace")(
                pybind11::arg("correlationId") = "fedcba9876543210fedcba9876543210");
            (*pipe)->setCaller(frozen);
        }
        REQUIRE(*(*pipe)->binding() == Text{"fedcba9876543210fedcba9876543210"});
        {
            rocketride::python::LockPython lock;
            pybind11::dict caller;
            caller["correlationId"] = 7;
            (*pipe)->setCaller(caller);
        }
        REQUIRE(!(*pipe)->binding());

        // putPipe clears it with the caller: the slot's next holder names none
        {
            rocketride::python::LockPython lock;
            pybind11::dict caller;
            caller["correlationId"] = id;
            (*pipe)->setCaller(caller);
        }
        REQUIRE((*pipe)->binding());
        REQUIRE_NO_ERROR(endpoint->putPipe(*pipe));
        auto next = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(next);
        REQUIRE(!(*next)->binding());
        REQUIRE_NO_ERROR(endpoint->putPipe(*next));
    }

    SECTION("traceId is monotonic and never reused across 10,000 cycles") {
        std::set<uint64_t> seen{(*first)->traceId};
        uint64_t last = (*first)->traceId;
        for (int i = 0; i < 10000; i++) {
            auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
            REQUIRE_NO_ERROR(pipe);
            REQUIRE((*pipe)->traceId > last);
            REQUIRE(seen.insert((*pipe)->traceId).second);
            last = (*pipe)->traceId;
            REQUIRE_NO_ERROR(endpoint->putPipe(*pipe));
        }
        // The whole run reused the one slot
        REQUIRE(endpoint->getPipeCount() == 1);
    }

    SECTION("the counter is a bare per-launch id from 1: nothing seeds it") {
        // The launch is named outside the engine (EaaS prefixes nodeId and
        // engineId on the wire, plan 7.4); in here the id is the counter alone
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);
        REQUIRE(((*pipe)->traceId >> 48) == 0);
        REQUIRE_NO_ERROR(endpoint->putPipe(*pipe));
    }

    SECTION("a new tree gets a minted id and carries the requested level") {
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::SUMMARY);
        REQUIRE_NO_ERROR(pipe);
        REQUIRE((*pipe)->traceId != 0);
        REQUIRE((*pipe)->traceLevel == PIPELINE_TRACE_LEVEL::SUMMARY);
        REQUIRE((*pipe)->bindDepth == 0);
        REQUIRE_NO_ERROR(endpoint->putPipe(*pipe));
    }

    SECTION("the argless form binds at the endpoint default") {
        auto pipe = endpoint->getPipe();
        REQUIRE_NO_ERROR(pipe);
        REQUIRE((*pipe)->traceLevel == endpoint->config.pipelineTraceLevel);
        REQUIRE_NO_ERROR(endpoint->putPipe(*pipe));
    }

    SECTION("joining an existing traceId shares the id and inherits the level") {
        auto first = endpoint->getPipe(PIPELINE_TRACE_LEVEL::FULL);
        REQUIRE_NO_ERROR(first);

        auto joined = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE,
                                        (*first)->traceId);
        REQUIRE_NO_ERROR(joined);
        REQUIRE((*joined)->traceId == (*first)->traceId);
        REQUIRE((*joined)->traceLevel == PIPELINE_TRACE_LEVEL::FULL);
        REQUIRE((*joined)->bindDepth == 1);

        // A third join reports the same id again, one level deeper still
        auto third =
            endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE, (*joined)->traceId);
        REQUIRE_NO_ERROR(third);
        REQUIRE((*third)->traceId == (*first)->traceId);
        REQUIRE((*third)->bindDepth == 2);

        REQUIRE_NO_ERROR(endpoint->putPipe(*third));
        REQUIRE_NO_ERROR(endpoint->putPipe(*joined));
        REQUIRE_NO_ERROR(endpoint->putPipe(*first));
    }

    SECTION("two pipes with the same traceId differ only in their slot") {
        auto first = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(first);
        auto second = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE,
                                        (*first)->traceId);
        REQUIRE_NO_ERROR(second);

        REQUIRE((*second)->traceId == (*first)->traceId);
        REQUIRE((*second)->pipeId != (*first)->pipeId);

        REQUIRE_NO_ERROR(endpoint->putPipe(*second));
        REQUIRE_NO_ERROR(endpoint->putPipe(*first));
    }

    SECTION("a joined tree outlives the pipe that minted its id") {
        auto first = endpoint->getPipe(PIPELINE_TRACE_LEVEL::SUMMARY);
        REQUIRE_NO_ERROR(first);
        auto id = (*first)->traceId;
        auto second = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE, id);
        REQUIRE_NO_ERROR(second);

        // The minting pipe goes back; the id is still live through the
        // second, so a third can still join
        REQUIRE_NO_ERROR(endpoint->putPipe(*first));
        auto third = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE, id);
        REQUIRE_NO_ERROR(third);
        REQUIRE((*third)->traceId == id);
        REQUIRE((*third)->traceLevel == PIPELINE_TRACE_LEVEL::SUMMARY);

        REQUIRE_NO_ERROR(endpoint->putPipe(*third));
        REQUIRE_NO_ERROR(endpoint->putPipe(*second));
    }

    SECTION("a released or unknown traceId is refused") {
        auto first = endpoint->getPipe(PIPELINE_TRACE_LEVEL::FULL);
        REQUIRE_NO_ERROR(first);
        auto released = (*first)->traceId;
        REQUIRE_NO_ERROR(endpoint->putPipe(*first));

        REQUIRE_ERROR(endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE, released),
                      Ec::NotFound, "Trace is not live");
        REQUIRE_ERROR(endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE, 0xFFFFFFFF),
                      Ec::NotFound, "Trace is not live");
    }

    SECTION("a released id never attaches to the slot's next holder") {
        auto first = endpoint->getPipe(PIPELINE_TRACE_LEVEL::FULL);
        REQUIRE_NO_ERROR(first);
        auto released = (*first)->traceId;
        REQUIRE_NO_ERROR(endpoint->putPipe(*first));

        // The same slot is busy again under a NEW tree: the moment it is
        // visible as busy it already carries the new id, never the old one
        auto next = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(next);
        REQUIRE((*next)->pipeId == (*first)->pipeId);
        REQUIRE((*next)->busy);
        REQUIRE((*next)->traceId != released);

        REQUIRE_ERROR(endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE, released),
                      Ec::NotFound, "Trace is not live");

        // While the new holder's own id is a valid tree to join
        auto child = endpoint->getPipe(PIPELINE_TRACE_LEVEL::FULL,
                                       (*next)->traceId);
        REQUIRE_NO_ERROR(child);
        REQUIRE((*child)->traceId == (*next)->traceId);
        REQUIRE((*child)->traceLevel == PIPELINE_TRACE_LEVEL::NONE);

        REQUIRE_NO_ERROR(endpoint->putPipe(*child));
        REQUIRE_NO_ERROR(endpoint->putPipe(*next));
    }

    SECTION("NONE and FULL bindings on one engine: only FULL emits") {
        // Swap in the capturing monitor for the section (a managed factory
        // Ptr, like the one monitor init installs)
        auto capture = new CaptureMonitor(
            rocketride::monitor::Monitor::FactoryArgs{"TestConsole"});
        rocketride::Ptr<rocketride::monitor::Monitor> mine(
            capture, [](rocketride::monitor::Monitor *p) { delete p; });
        auto saved = std::move(::rocketride::config::monitor());
        ::rocketride::config::monitor() = std::move(mine);
        util::Guard restore{[] {}, [&] {
                                ::rocketride::config::monitor() = std::move(saved);
                            }};

        auto quiet = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(quiet);
        auto loud = endpoint->getPipe(PIPELINE_TRACE_LEVEL::FULL);
        REQUIRE_NO_ERROR(loud);

        auto quietEntry = test.getDummyEntry("quiet.txt");
        auto loudEntry = test.getDummyEntry("loud.txt");

        REQUIRE_NO_ERROR((*quiet)->open(quietEntry));
        REQUIRE_NO_ERROR((*quiet)->close());
        REQUIRE(capture->lines.empty());

        REQUIRE_NO_ERROR((*loud)->open(loudEntry));
        REQUIRE_NO_ERROR((*loud)->close());
        REQUIRE(capture->lines.size() == 2);

        // BEGIN*pipeId*componentId*traceId*trace (no engine-wide pipe
        // count: a holder of a shared engine must not learn it)
        auto begin = fields(capture->lines[0]);
        REQUIRE(begin.size() == 5);
        REQUIRE(begin[0] == "BEGIN");
        REQUIRE(std::stoull(begin[1], nullptr, 16) == (*loud)->pipeId);
        REQUIRE(begin[2] == "loud.txt");
        REQUIRE(std::stoull(begin[3], nullptr, 16) == (*loud)->traceId);
        REQUIRE(begin[4] == "{}");

        auto end = fields(capture->lines[1]);
        REQUIRE(end.size() == 5);
        REQUIRE(end[0] == "END");
        REQUIRE(std::stoull(end[3], nullptr, 16) == (*loud)->traceId);

        // A '*' in the entry name cannot shift the fields after it
        capture->lines.clear();
        auto starred = test.getDummyEntry("a*b*c.txt");
        REQUIRE_NO_ERROR((*loud)->open(starred));
        REQUIRE_NO_ERROR((*loud)->close());
        REQUIRE(capture->lines.size() == 2);
        auto starredBegin = fields(capture->lines[0]);
        REQUIRE(starredBegin[2] == "abc.txt");
        REQUIRE(std::stoull(starredBegin[3], nullptr, 16) == (*loud)->traceId);
        REQUIRE(starredBegin[4] == "{}");

        REQUIRE_NO_ERROR(endpoint->putPipe(*loud));
        REQUIRE_NO_ERROR(endpoint->putPipe(*quiet));
    }

    SECTION("joined pipes inherit the tree depth and stop at the limit") {
        // Each join starts one level deeper than the deepest busy pipe of
        // the tree, so a node that opens a sub-pipe of itself is bounded by
        // the same limit as in-pipe recursion. Join one tree repeatedly.
        std::vector<ServicePipe> chain;
        auto root = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(root);
        REQUIRE((*root)->bindDepth == 0);
        chain.push_back(*root);

        for (int depth = 1; depth <= filter::pipe::CONST_MAX_BIND_DEPTH;
             depth++) {
            auto child = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE,
                                           (*root)->traceId);
            REQUIRE_NO_ERROR(child);
            REQUIRE((*child)->bindDepth == depth);
            REQUIRE((*child)->traceId == (*root)->traceId);
            chain.push_back(*child);
        }

        // The next join would stand past the limit: refused before any
        // pipe is built for it, and the engine keeps serving
        auto pipesBefore = endpoint->getPipeCount();
        REQUIRE_ERROR(
            endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE, (*root)->traceId),
            Ec::Recursion, "Pipeline binding depth exceeded");
        REQUIRE(endpoint->getPipeCount() == pipesBefore);

        // With the deepest pipe back, a join lands at the limit again
        auto deepest = chain.back();
        chain.pop_back();
        REQUIRE_NO_ERROR(endpoint->putPipe(deepest));
        auto again =
            endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE, (*root)->traceId);
        REQUIRE_NO_ERROR(again);
        REQUIRE((*again)->bindDepth == filter::pipe::CONST_MAX_BIND_DEPTH);
        chain.push_back(*again);

        // The deepest child cannot even serve one callback on its own pipe
        auto entry = test.getDummyEntry("deepest.txt");
        REQUIRE_ERROR(chain.back()->open(entry), Ec::Recursion,
                      "Pipeline binding depth exceeded");
        REQUIRE(entry.objectFailed());

        // Release the whole chain; a fresh root starts at zero again
        for (auto it = chain.rbegin(); it != chain.rend(); ++it)
            REQUIRE_NO_ERROR(endpoint->putPipe(*it));
        auto fresh = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(fresh);
        REQUIRE((*fresh)->bindDepth == 0);
        REQUIRE_NO_ERROR(endpoint->putPipe(*fresh));
    }

    SECTION("trace level names parse in any case") {
        PIPELINE_TRACE_LEVEL level = PIPELINE_TRACE_LEVEL::NONE;
        REQUIRE(IServiceEndpoint::parseTraceLevel("Full"_tv, level));
        REQUIRE(level == PIPELINE_TRACE_LEVEL::FULL);
        REQUIRE(IServiceEndpoint::parseTraceLevel("SUMMARY"_tv, level));
        REQUIRE(level == PIPELINE_TRACE_LEVEL::SUMMARY);
        REQUIRE(IServiceEndpoint::parseTraceLevel("metadata"_tv, level));
        REQUIRE(level == PIPELINE_TRACE_LEVEL::METADATA);
        REQUIRE(IServiceEndpoint::parseTraceLevel("None"_tv, level));
        REQUIRE(level == PIPELINE_TRACE_LEVEL::NONE);

        // An unknown name is reported and leaves the level alone
        level = PIPELINE_TRACE_LEVEL::FULL;
        REQUIRE_FALSE(IServiceEndpoint::parseTraceLevel("verbose"_tv, level));
        REQUIRE(level == PIPELINE_TRACE_LEVEL::FULL);
        REQUIRE_FALSE(IServiceEndpoint::parseTraceLevel(""_tv, level));
        REQUIRE(level == PIPELINE_TRACE_LEVEL::FULL);
    }

    SECTION("the recursion guard fails the entry at the depth limit") {
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);

        // Stand at the limit: the next nesting is one too many
        (*pipe)->bindDepth = filter::pipe::CONST_MAX_BIND_DEPTH;

        auto entry = test.getDummyEntry("deep.txt");
        REQUIRE_ERROR((*pipe)->open(entry), Ec::Recursion,
                      "Pipeline binding depth exceeded");
        REQUIRE(entry.objectFailed());
        REQUIRE(entry.completionCode().code() == Ec::Recursion);

        // The guard restored the count, so the pipe serves the next request
        REQUIRE((*pipe)->bindDepth == filter::pipe::CONST_MAX_BIND_DEPTH);
        (*pipe)->bindDepth = 0;
        auto next = test.getDummyEntry("next.txt");
        REQUIRE_NO_ERROR((*pipe)->open(next));
        REQUIRE_NO_ERROR((*pipe)->close());
        REQUIRE_FALSE(next.objectFailed());

        REQUIRE_NO_ERROR(endpoint->putPipe(*pipe));
    }

    SECTION("a cancel fails every lane but close, and dies with the binding") {
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);
        REQUIRE_FALSE((*pipe)->isCancelled());

        // The request is open and writing when the caller cancels
        auto entry = test.getDummyEntry("cancelled.txt");
        REQUIRE_NO_ERROR((*pipe)->open(entry));
        REQUIRE((*pipe)->requestCancel());

        // The next lane fails with Cancelled and the entry carries the code
        REQUIRE_ERROR((*pipe)->writeText(u"more text"_tv), Ec::Cancelled,
                      "Pipeline request cancelled");
        REQUIRE(entry.objectFailed());
        REQUIRE(entry.completionCode().code() == Ec::Cancelled);

        // The close's flush pass is refused like any lane, its close pass
        // still runs, so the pipe releases its object and its slot; the
        // close answers with the request's code
        REQUIRE_ERROR((*pipe)->close(), Ec::Cancelled,
                      "Pipeline request cancelled");
        REQUIRE((*pipe)->currentEntry == nullptr);
        REQUIRE_NO_ERROR(endpoint->putPipe(*pipe));

        // The next holder of the slot starts clean
        auto again = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(again);
        REQUIRE_FALSE((*again)->isCancelled());
        auto fresh = test.getDummyEntry("fresh.txt");
        REQUIRE_NO_ERROR((*again)->open(fresh));
        REQUIRE_NO_ERROR((*again)->close());
        REQUIRE_FALSE(fresh.objectFailed());
        REQUIRE_NO_ERROR(endpoint->putPipe(*again));
    }

    SECTION("a cancel is accepted until the close pass begins, then refused as too late") {
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);

        // Open and not yet closing: accepted, and a second cancel of the
        // same request is answered the same way
        auto entry = test.getDummyEntry("accepted.txt");
        REQUIRE_NO_ERROR((*pipe)->open(entry));
        REQUIRE((*pipe)->requestCancel());
        REQUIRE((*pipe)->requestCancel());
        REQUIRE((*pipe)->isCancelled());

        // The close pass reports the accepted cancel; the request stays
        // cancelled, so a cancel after it is still answered yes
        REQUIRE((*pipe)->beginClosePass());
        REQUIRE((*pipe)->requestCancel());
        REQUIRE_NO_ERROR(endpoint->putPipe(*pipe));

        // A request whose close pass has begun with no cancel: every later
        // cancel is refused and leaves the request uncancelled
        auto next = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(next);
        auto done = test.getDummyEntry("done.txt");
        REQUIRE_NO_ERROR((*next)->open(done));
        REQUIRE_NO_ERROR((*next)->close());
        REQUIRE_FALSE((*next)->requestCancel());
        REQUIRE_FALSE((*next)->isCancelled());
        REQUIRE_FALSE(done.objectFailed());
        REQUIRE_NO_ERROR(endpoint->putPipe(*next));
    }

    SECTION("a cancelled pipe put back without its close is closed failed") {
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);

        // Cancelled with its object still open, then handed back: putPipe
        // closes the object itself, and that close answers Cancelled
        auto entry = test.getDummyEntry("abandoned.txt");
        REQUIRE_NO_ERROR((*pipe)->open(entry));
        REQUIRE((*pipe)->requestCancel());
        REQUIRE_NO_ERROR(endpoint->putPipe(*pipe));

        // The object ended failed with the request's code, and the pipe let
        // go of it
        REQUIRE(entry.objectFailed());
        REQUIRE(entry.completionCode().code() == Ec::Cancelled);
        REQUIRE((*pipe)->currentEntry == nullptr);
    }

    SECTION("END trace reports cancel/error instead of response for failed objects (R08-C04-05-b1)") {
        auto capture = new CaptureMonitor(
            rocketride::monitor::Monitor::FactoryArgs{"TestConsole"});
        rocketride::Ptr<rocketride::monitor::Monitor> mine(
            capture, [](rocketride::monitor::Monitor *p) { delete p; });
        auto saved = std::move(::rocketride::config::monitor());
        ::rocketride::config::monitor() = std::move(mine);
        util::Guard restore{[] {}, [&] {
                                ::rocketride::config::monitor() = std::move(saved);
                            }};

        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::FULL);
        REQUIRE_NO_ERROR(pipe);

        auto findEndPayload = [&]() -> json::Value {
            for (const auto &line : capture->lines) {
                auto f = fields(line);
                if (f.size() == 5 && f[0] == "END") {
                    auto parsed = json::parse(f[4]);
                    REQUIRE_NO_ERROR(parsed);
                    return *parsed;
                }
            }
            FAIL("No END trace line captured");
            return {};
        };

        // Cancelled object with populated response must emit cancelled error, not response
        {
            capture->lines.clear();
            auto entry = test.getDummyEntry("cancelled-with-response.txt");
            REQUIRE_NO_ERROR((*pipe)->open(entry));
            json::Value resp;
            resp["documents"] = json::Value(json::arrayValue);
            resp["documents"].append("leaked-doc");
            entry.response(resp);
            REQUIRE((*pipe)->requestCancel());
            REQUIRE_ERROR((*pipe)->close(), Ec::Cancelled,
                          "Pipeline request cancelled");

            auto end = findEndPayload();
            REQUIRE(end["result"].asString() == "cancelled");
            REQUIRE_FALSE(end["error"].asString().empty());
            REQUIRE(end["code"].asString() == "Cancelled");
            REQUIRE_FALSE(end.isMember("documents"));
        }

        // Re-acquire clean pipe for non-cancelled failed object
        REQUIRE_NO_ERROR(endpoint->putPipe(*pipe));
        pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::FULL);
        REQUIRE_NO_ERROR(pipe);
        {
            capture->lines.clear();
            auto entry = test.getDummyEntry("failed-with-response.txt");
            REQUIRE_NO_ERROR((*pipe)->open(entry));
            json::Value resp;
            resp["documents"] = json::Value(json::arrayValue);
            resp["documents"].append("leaked-doc");
            entry.response(resp);
            entry.completionCode(APERR(Ec::Failed, "downstream boom"));
            REQUIRE_NO_ERROR((*pipe)->close());

            auto end = findEndPayload();
            REQUIRE(end["result"].asString() == "error");
            REQUIRE(end["error"].asString().find("downstream boom") !=
                    std::string::npos);
            REQUIRE(end["code"].asString() == "Failed");
            REQUIRE_FALSE(end.isMember("documents"));
        }

        // Completed object still includes its response at FULL trace level
        {
            capture->lines.clear();
            auto entry = test.getDummyEntry("completed-with-response.txt");
            REQUIRE_NO_ERROR((*pipe)->open(entry));
            json::Value resp;
            resp["documents"] = json::Value(json::arrayValue);
            resp["documents"].append("ok-doc");
            entry.response(resp);
            REQUIRE_NO_ERROR((*pipe)->close());

            auto end = findEndPayload();
            REQUIRE(end.isMember("documents"));
            REQUIRE(end["documents"].size() == 1);
            REQUIRE_FALSE(end.isMember("result"));
        }

        REQUIRE_NO_ERROR(endpoint->putPipe(*pipe));
    }

    SECTION("cb_open / putPipe / GIL-less teardown release pyCurrentEntry without SIGSEGV (R15-C11-01-b1, R08-C11-06-b1)") {
        // Part 1: cb_open followed by putPipe (skipping cb_close, as happens
        // when writeText throws) must clear pyCurrentEntry under the GIL.
        {
            auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
            REQUIRE_NO_ERROR(pipe);
            _block() {
                rocketride::python::LockPython lock;
                py::object engMod = py::module_::import("engLib");
                py::object pyEntry = engMod.attr("Entry")();
                pyEntry.attr("name") = "skipped-cb-close.txt";
                (*pipe)->cb_open(pyEntry);
                REQUIRE(static_cast<bool>((*pipe)->pyCurrentEntry));
            }
            // GIL is released here; putPipe closes the entry and clears pyCurrentEntry
            REQUIRE_NO_ERROR(endpoint->putPipe(*pipe));
            REQUIRE_FALSE(static_cast<bool>((*pipe)->pyCurrentEntry));
        }

        // Part 2: tearing down an endpoint while a filter instance still holds
        // the sole Python reference to an Entry (without the GIL held) must
        // acquire the GIL in endFilterInstance rather than crashing in
        // pybind11_object_dealloc -> PyErr_Fetch.
        {
            test::IFilterTest teardownTest({"pipe", "rocketride.null", "bottom"});
            REQUIRE_NO_ERROR(teardownTest.connect());
            auto pipe = teardownTest.getPipe();
            REQUIRE_NO_ERROR(pipe);
            _block() {
                rocketride::python::LockPython lock;
                py::object engMod = py::module_::import("engLib");
                py::object pyEntry = engMod.attr("Entry")();
                pyEntry.attr("name") = "teardown-retained.txt";
                (*pipe)->cb_open(pyEntry);
                // Drop local ref so (*pipe)->pyCurrentEntry is the sole ref
                pyEntry = {};
            }
            // GIL is NOT held here: disconnect() runs endEndpoint() ->
            // endFilterInstance() / ~IServiceFilterInstance() on this C++ thread
            REQUIRE_FALSE(::PyGILState_Check());
            pipe.reset();
            REQUIRE_NO_ERROR(teardownTest.disconnect());
        }

        // Part 3: a duplicate cb_open while an Entry is already open throws
        // without clearing pyCurrentEntry, so the active Entry stays alive
        // through close() / putPipe() even after the caller drops its own ref.
        {
            auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
            REQUIRE_NO_ERROR(pipe);
            _block() {
                rocketride::python::LockPython lock;
                py::object engMod = py::module_::import("engLib");
                py::object first = engMod.attr("Entry")();
                first.attr("name") = "active-entry.txt";
                py::object second = engMod.attr("Entry")();
                second.attr("name") = "duplicate-entry.txt";
                (*pipe)->cb_open(first);
                REQUIRE_THROWS_AS((*pipe)->cb_open(second), Error);
                REQUIRE(static_cast<bool>((*pipe)->pyCurrentEntry));
                REQUIRE((*pipe)->pyCurrentEntry.is(first));
                first = {};
                second = {};
                py::module_::import("gc").attr("collect")();
                (*pipe)->cb_close();
                REQUIRE_FALSE(static_cast<bool>((*pipe)->pyCurrentEntry));
            }
            REQUIRE_NO_ERROR(endpoint->putPipe(*pipe));
        }
    }

    REQUIRE_NO_ERROR(test.disconnect());
}

//-----------------------------------------------------------------------------
// Calls into a pipe's instances from another thread (6, 8). A
// node's handle counts its call in on the pipe (inflight) before it checks
// the binding, and out when it ends; the last call out of a quarantined pipe
// gives it back (BoundCall, bindings.cpp). Each section stands in for such a
// call on a thread of its own, making the same counts
//-----------------------------------------------------------------------------
namespace {
// Count a stand-in call out, as BoundCall does
void countOut(const ServiceEndpoint &endpoint, const ServicePipe &pipe) {
    if (pipe->inflight.fetch_sub(1) == 1) endpoint->givePipeBack(pipe);
}

// A filter of a pipe's stack whose end shows: the first under the pipe
// head. The stack's last filter is the bottom one, whose endFilterInstance
// resets nothing (bottom.hpp), so its links read whole after any end
ServiceInstance endedFilter(const ServiceEndpoint &endpoint,
                            const ServicePipe &pipe) {
    return endpoint->m_instanceStacks[pipe->pipeId].at(1);
}

// The state putPipe() leaves a pipe in when its wait for a call timed out
void quarantine(const ServicePipe &pipe) {
    pipe->closing = true;
    pipe->quarantinedGeneration = pipe->generation.load();
}
}  // namespace

TEST_CASE("store::calls from another thread") {
    test::IFilterTest test({"pipe", "rocketride.null", "bottom"});
    REQUIRE_NO_ERROR(test.connect());

    auto first = test.getPipe();
    REQUIRE_NO_ERROR(first);
    auto endpoint = (*first)->endpoint;
    REQUIRE_NO_ERROR(test.putPipe(*first));

    SECTION("a call counted in before the ending mark binds and ends before the pass (item 5)") {
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);
        ServicePipe held = *pipe;
        ServiceInstance node = endpoint->m_instanceStacks[held->pipeId].back();
        REQUIRE_FALSE(node->isBound());

        // The call is counted in after putPipe()'s first wait has looked,
        // and binds the node before the mark (it reads no mark); it is
        // still inside the chain for a while after. Before the second wait,
        // the pass ran meanwhile: it ended the node under the call, or,
        // with the bind a moment later, passed it unbound and left the
        // call's bind in place for the next caller
        std::atomic<int> bindResult{-1};
        std::atomic<bool> boundWhenEnded{false};
        std::thread call;
        util::Guard joinCall{[] {}, [&] {
                                 if (call.joinable()) call.join();
                             }};
        util::Guard noHook{[] {}, [] {
                               IServiceEndpoint::putPipeBeforeMark = nullptr;
                           }};
        IServiceEndpoint::putPipeBeforeMark = [&](const ServicePipe &ending) {
            ending->inflight.fetch_add(1);
            call = std::thread([&, ending] {
                bindResult = node->bindToGeneration() ? 0 : 1;
                std::this_thread::sleep_for(std::chrono::milliseconds(200));
                boundWhenEnded = node->isBound();
                countOut(endpoint, ending);
            });
            while (bindResult.load() < 0)
                std::this_thread::sleep_for(std::chrono::milliseconds(1));
        };

        REQUIRE_NO_ERROR(endpoint->putPipe(held));
        REQUIRE(call.joinable());
        call.join();

        // The call bound the node and found it bound to its end; the pass
        // ended it after, so nothing is left bound for the next caller
        REQUIRE(bindResult.load() == 1);
        REQUIRE(boundWhenEnded.load());
        REQUIRE_FALSE(node->isBound());
        REQUIRE_FALSE(held->busy.load());
    }

    SECTION("the endpoint's end waits for a call in flight; no filter is ended under it (item 6)") {
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);
        ServicePipe held = *pipe;
        ServiceInstance node = endedFilter(endpoint, held);

        // A late call still inside the chain of a pipe put back quarantined
        // when the end begins. Before, the end reset the filters' pipe,
        // pDown and endpoint under it and freed them
        held->inflight.fetch_add(1);
        quarantine(held);
        std::atomic<bool> wholeWhenEnded{false};
        std::thread call([&] {
            std::this_thread::sleep_for(std::chrono::milliseconds(200));
            wholeWhenEnded = node->pipe && node->endpoint;
            countOut(endpoint, held);
        });
        util::Guard joinCall{[] {}, [&] {
                                 if (call.joinable()) call.join();
                             }};
        REQUIRE_NO_ERROR(test.disconnect());
        call.join();

        // The end waited for the call and its quarantine, then ended
        // everything
        REQUIRE(wholeWhenEnded.load());
        REQUIRE_FALSE(held->busy.load());
        REQUIRE(endpoint->m_instanceStacks.empty());
        REQUIRE(node->pipe == nullptr);
    }

    SECTION("a call that outlives the end's bound keeps the endpoint whole (item 6)") {
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);
        ServicePipe held = *pipe;
        ServiceInstance node = endedFilter(endpoint, held);

        // Still in flight when the end's 5 s are up: nothing is ended, and
        // the end says so (review of #3710 item 6: it returned success)
        held->inflight.fetch_add(1);
        quarantine(held);
        REQUIRE_ERROR(test.disconnect(), Ec::Timeout,
                      "The endpoint was not ended");
        REQUIRE_FALSE(endpoint->m_instanceStacks.empty());
        REQUIRE(node->pipe != nullptr);
        REQUIRE(node->endpoint != nullptr);

        // Left whole, it hands out and takes back nothing (review item 2)
        REQUIRE_ERROR(endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE),
                      Ec::InvalidCommand, "The endpoint is ending");

        // The call ends and gives the pipe back; a later end ends it all
        countOut(endpoint, held);
        REQUIRE_FALSE(held->busy.load());
        REQUIRE_NO_ERROR(endpoint->endEndpoint());
        REQUIRE(endpoint->m_instanceStacks.empty());
    }

    SECTION("a count-out that stalled past the pipe's next quarantine takes nothing (item 8)") {
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);
        ServicePipe held = *pipe;

        // This binding's putPipe() quarantined the pipe, its late call still
        // in flight
        held->inflight.fetch_add(1);
        quarantine(held);

        // The last call of an earlier binding saw the count reach zero, then
        // stalled before it looked at the mark, past that binding's release
        // and this binding's quarantine; it looks now. Before, the mark was a
        // flag it exchanged, and it gave the pipe back with this binding's
        // late call still inside it
        REQUIRE_FALSE(held->takeQuarantine());
        REQUIRE(held->quarantinedGeneration.load() == held->generation.load());
        REQUIRE(held->busy.load());

        // The late call ends: the mark is taken once, and the pipe given back
        countOut(endpoint, held);
        REQUIRE(held->quarantinedGeneration.load() == 0);
        REQUIRE_FALSE(held->takeQuarantine());
        REQUIRE_FALSE(held->busy.load());
    }

    REQUIRE_NO_ERROR(test.disconnect());
}

//-----------------------------------------------------------------------------
// The flush pass and the close pass over real Python nodes. Four nodes stand
// on one stack, each defining the flush hook its own way: `flush` only,
// `closing` only (the older name), both, and neither. Each records what the
// engine called on it, and whether its object had already failed when its
// close hook ran. The hook named in the package's `state` cancels the request
// through the pipe, as a caller's cancel frame does, and records the engine's
// answer. The nodes are Python packages injected into sys.modules and
// registered for the test thread as custom services, so nothing in nodes/ is
// touched.
//-----------------------------------------------------------------------------
namespace flushpass {
namespace py = pybind11;

// The four node types, in stack order; each is also its package's name
constexpr const char *kTypes[] = {"fp_flush", "fp_closing", "fp_both",
                                  "fp_neither"};

// The nodes. Run again for every section: fresh records each time
constexpr const char *kSource = R"PY(
import importlib.machinery
import sys
import types

from rocketlib import IGlobalBase, IInstanceBase

log = []              # what the engine called, in order: flush:, closing:, close:, and cancel: with its answer
failed_at_close = []  # whether the object had failed when each close hook ran, in order
state = {'cancel_in': None, 'prevent': False, 'raise_in': []}  # the hook that cancels, whether it then stops the flush there, and the close hooks that raise


def _cancel_here(node, where):
    # Only the hook the test named cancels: through the pipe, recording the engine's answer
    if state['cancel_in'] != where:
        return
    accepted = node.instance.pipe.cancel()
    log.append('cancel:' + ('accepted' if accepted else 'refused'))
    if state['prevent']:
        node.preventDefault()


def _closed(node, name):
    # A close hook: recorded with whether the object had failed by then; one the test named then raises
    log.append('close:' + name)
    failed_at_close.append(bool(node.instance.currentObject.objectFailed))
    _cancel_here(node, 'close:' + name)
    if 'close:' + name in state['raise_in']:
        raise RuntimeError('close failed: ' + name)


class IGlobal(IGlobalBase):
    pass


class FlushOnly(IInstanceBase):
    def flush(self):
        log.append('flush:fp_flush')
        _cancel_here(self, 'flush:fp_flush')

    def close(self):
        _closed(self, 'fp_flush')


class ClosingOnly(IInstanceBase):
    def closing(self):
        log.append('closing:fp_closing')
        _cancel_here(self, 'closing:fp_closing')

    def close(self):
        _closed(self, 'fp_closing')


class Both(IInstanceBase):
    def flush(self):
        log.append('flush:fp_both')
        _cancel_here(self, 'flush:fp_both')

    def closing(self):
        log.append('closing:fp_both')

    def close(self):
        _closed(self, 'fp_both')


class Neither(IInstanceBase):
    def close(self):
        _closed(self, 'fp_neither')


def _module(name, **attrs):
    # A module the engine imports by name, holding the given attributes
    module = types.ModuleType(name)
    module.__spec__ = importlib.machinery.ModuleSpec(name, None)
    module.__dict__.update(attrs)
    sys.modules[name] = module
    return module


# The records' package, then one package per node: IGlobal and IInstance submodules
_module('fptest', log=log, failed_at_close=failed_at_close, state=state).__path__ = []
for name, cls in (('fp_flush', FlushOnly), ('fp_closing', ClosingOnly), ('fp_both', Both), ('fp_neither', Neither)):
    _module(name).__path__ = []
    _module(name + '.IGlobal', IGlobal=IGlobal)
    _module(name + '.IInstance', IInstance=cls)
)PY";

// Installs the packages, in a scope of their own (named, so the classes
// carry a module name of their own)
void install() {
    // Under the GIL, the source runs in a fresh named scope, so nothing it
    // defines collides with another test's source
    rocketride::python::LockPython lock;
    py::dict scope;
    scope["__name__"] = "fptest_source";
    py::exec(kSource, scope);
}

// The nodes' service definitions: python filters, each its own package
json::Value definitions() {
    json::Value list = json::arrayValue;
    for (const char *type : kTypes) {
        // The shape every python filter definition has
        json::Value def = R"({
            "register": "filter", "node": "python", "classType": ["text"],
            "capabilities": [], "lanes": {"text": ["text"]},
            "icon": "data:image/svg+xml;base64,PHN2Zy8+"
        })"_json;

        // Named, addressed and loaded as this type, with one property
        const std::string label = std::string(type) + ".label";
        def["title"] = type;
        def["protocol"] = _ts(type, "://");
        def["path"] = type;
        def["prefix"] = type;
        def["propertyDefinitions"][label]["type"] = "string";
        def["propertyDefinitions"][label]["title"] = "Label";
        def["properties"].append(label.c_str());
        list.append(def);
    }
    return list;
}

// One of the package's string lists
std::vector<std::string> strings(const char *name) {
    // Copied out under the GIL, in the order the nodes appended them
    rocketride::python::LockPython lock;
    std::vector<std::string> out;
    for (auto item : py::module_::import("fptest").attr(name))
        out.push_back(py::cast<std::string>(item));
    return out;
}

// The package's record of whether the object had failed at each close hook
std::vector<bool> failedAtClose() {
    // Copied out under the GIL, one flag per close hook, in hook order
    rocketride::python::LockPython lock;
    std::vector<bool> out;
    for (auto item : py::module_::import("fptest").attr("failed_at_close"))
        out.push_back(py::cast<bool>(item));
    return out;
}

// Names the hook that cancels the request, and whether it then stops the
// flush pass there (preventDefault: no node boundary follows it)
void cancelIn(const char *where, bool prevent = false) {
    // Written under the GIL into the dict every hook reads
    rocketride::python::LockPython lock;
    auto state = py::module_::import("fptest").attr("state");
    state["cancel_in"] = where;
    state["prevent"] = prevent;
}

// Names the close hooks that raise once they have recorded their close
void raiseIn(const std::vector<std::string> &hooks) {
    // Written under the GIL into the dict every hook reads
    rocketride::python::LockPython lock;
    auto state = py::module_::import("fptest").attr("state");
    py::list names;
    for (const auto &hook : hooks) names.append(hook);
    state["raise_in"] = names;
}

using Log = std::vector<std::string>;
using Flags = std::vector<bool>;

// The binding current on the thread each time fp_neither's binding ended
// (its endInstance), in order
std::vector<Text> endedIn;

// fp_neither's instance: the Python filter's own, recording the binding
// current on the thread as its binding ends
class RecordingInstance : public rocketride::store::filter::python::IFilterInstance {
public:
    using Parent = rocketride::store::filter::python::IFilterInstance;
    using Parent::Parent;

    Error endBinding() noexcept override {
        endedIn.push_back(egress::currentBinding());
        return Parent::endBinding();
    }
};
}  // namespace flushpass

TEST_CASE("store::flushPass") {
    using namespace flushpass;
    using PyFilterGlobal = rocketride::store::filter::python::IFilterGlobal;
    using PyFilterInstance = rocketride::store::filter::python::IFilterInstance;
    using rocketride::store::python_base::IPythonGlobalBase;
    using rocketride::store::python_base::IPythonInstanceBase;

    // The nodes: their packages, their definitions for this thread, their
    // factories
    install();
    auto scope = IServices::withCustomServices(definitions());
    REQUIRE_NO_ERROR(scope);

    // Each node type is a python filter: one global and one instance
    // factory, registered for the test and removed with it
    auto flushGlobal =
        Factory::makeFactory<PyFilterGlobal, IPythonGlobalBase>("fp_flush"_itv);
    auto flushInstance =
        Factory::makeFactory<PyFilterInstance, IPythonInstanceBase>(
            "fp_flush"_itv);
    auto closingGlobal =
        Factory::makeFactory<PyFilterGlobal, IPythonGlobalBase>(
            "fp_closing"_itv);
    auto closingInstance =
        Factory::makeFactory<PyFilterInstance, IPythonInstanceBase>(
            "fp_closing"_itv);
    auto bothGlobal =
        Factory::makeFactory<PyFilterGlobal, IPythonGlobalBase>("fp_both"_itv);
    auto bothInstance =
        Factory::makeFactory<PyFilterInstance, IPythonInstanceBase>(
            "fp_both"_itv);
    auto neitherGlobal = Factory::makeFactory<PyFilterGlobal, IPythonGlobalBase>(
        "fp_neither"_itv);
    auto neitherInstance =
        Factory::makeFactory<RecordingInstance, IPythonInstanceBase>(
            "fp_neither"_itv);
    REQUIRE_NO_ERROR(Factory::registerFactory(
        flushGlobal, flushInstance, closingGlobal, closingInstance, bothGlobal,
        bothInstance, neitherGlobal, neitherInstance));
    util::Guard deregister{[] {}, [&] {
                               Factory::deregisterFactory(
                                   flushGlobal, flushInstance, closingGlobal,
                                   closingInstance, bothGlobal, bothInstance,
                                   neitherGlobal, neitherInstance);
                           }};

    // The four nodes ride the task file in stack order, each configured
    json::Value taskConfig = json::objectValue;
    for (const char *type : kTypes) {
        // One component per node, its config naming it
        json::Value node = json::objectValue;
        node["id"] = type;
        node["provider"] = type;
        node["config"]["label"] = type;
        taskConfig["config"]["service"]["filters"].append(node);
    }

    test::IFilterTest test({"pipe", "bottom"}, taskConfig);
    REQUIRE_NO_ERROR(test.connect());

    // One request: a pipe with its object open, inside the request's binding
    // as its opener sets it (checked once the binding ends, below)
    auto pipe = test.getPipe();
    REQUIRE_NO_ERROR(pipe);
    const std::string binding = "0123456789abcdef0123456789abcdef";
    {
        rocketride::python::LockPython lock;
        pybind11::dict caller;
        caller["correlationId"] = binding;
        (*pipe)->setCaller(caller);
    }
    endedIn.clear();
    auto entry = test.getDummyEntry("flush.txt");
    REQUIRE_NO_ERROR((*pipe)->open(entry));

    SECTION("the flush pass calls flush, falls back to closing, never both") {
        // No cancel: the close answers the object's result
        REQUIRE_NO_ERROR((*pipe)->close());

        // flush where defined, closing where only it is, flush alone where
        // both are, nothing where neither is; then every close
        REQUIRE(strings("log") ==
                Log{"flush:fp_flush", "closing:fp_closing", "flush:fp_both",
                    "close:fp_flush", "close:fp_closing", "close:fp_both",
                    "close:fp_neither"});
        REQUIRE(failedAtClose() == Flags{false, false, false, false});
        REQUIRE_FALSE(entry.objectFailed());
    }

    SECTION("a cancel during the flush pass skips the flushes still to come, fails the object, and every close runs") {
        // The first node to flush cancels the request while it flushes
        cancelIn("flush:fp_flush");

        // The close answers with the request's code
        REQUIRE_ERROR((*pipe)->close(), Ec::Cancelled,
                      "Pipeline request cancelled");

        // The cancel was accepted; no node after it flushed; every node
        // closed, each seeing its object already failed
        REQUIRE(strings("log") ==
                Log{"flush:fp_flush", "cancel:accepted", "close:fp_flush",
                    "close:fp_closing", "close:fp_both", "close:fp_neither"});
        REQUIRE(failedAtClose() == Flags{true, true, true, true});
        REQUIRE(entry.objectFailed());
        REQUIRE(entry.completionCode().code() == Ec::Cancelled);

        // The request stays cancelled: a later cancel is answered the same
        REQUIRE((*pipe)->requestCancel());
    }

    SECTION("a cancel in the last flush, with no node boundary left, still fails the object before any close hook") {
        // The last flushing node cancels and then stops the pass itself, so
        // the binder never meets the cancel at a node boundary
        cancelIn("flush:fp_both", true);

        REQUIRE_ERROR((*pipe)->close(), Ec::Cancelled,
                      "Pipeline request cancelled");

        // Every flush ran; the close pass failed the object as it began, so
        // no close hook saw it whole
        REQUIRE(strings("log") ==
                Log{"flush:fp_flush", "closing:fp_closing", "flush:fp_both",
                    "cancel:accepted", "close:fp_flush", "close:fp_closing",
                    "close:fp_both", "close:fp_neither"});
        REQUIRE(failedAtClose() == Flags{true, true, true, true});
        REQUIRE(entry.objectFailed());
        REQUIRE(entry.completionCode().code() == Ec::Cancelled);
    }

    SECTION("a cancel once the close pass has begun is too late and changes nothing") {
        // The first node to close tries to cancel the request from its close
        cancelIn("close:fp_flush");

        // The close answers with the object's real result
        REQUIRE_NO_ERROR((*pipe)->close());

        // The cancel was refused, every close still ran, and no node saw a
        // failed object
        REQUIRE(strings("log") ==
                Log{"flush:fp_flush", "closing:fp_closing", "flush:fp_both",
                    "close:fp_flush", "cancel:refused", "close:fp_closing",
                    "close:fp_both", "close:fp_neither"});
        REQUIRE(failedAtClose() == Flags{false, false, false, false});
        REQUIRE_FALSE(entry.objectFailed());
        REQUIRE_FALSE((*pipe)->isCancelled());
    }

    SECTION("a close that raises lets every node after it close, and the close answers its error") {
        // The first node's close raises: the nodes after it still
        // close, each releasing what it holds
        raiseIn({"close:fp_flush"});

        auto ccode = (*pipe)->close();
        REQUIRE(ccode);
        REQUIRE(ccode.message().contains("close failed: fp_flush"));

        // Every flush, then every close, the raising one first
        REQUIRE(strings("log") ==
                Log{"flush:fp_flush", "closing:fp_closing", "flush:fp_both",
                    "close:fp_flush", "close:fp_closing", "close:fp_both",
                    "close:fp_neither"});
    }

    SECTION("two closes that raise: every node still closes, and the first error is the answer") {
        raiseIn({"close:fp_closing", "close:fp_neither"});

        auto ccode = (*pipe)->close();
        REQUIRE(ccode);
        REQUIRE(ccode.message().contains("close failed: fp_closing"));
        REQUIRE_FALSE(ccode.message().contains("close failed: fp_neither"));

        REQUIRE(strings("log") ==
                Log{"flush:fp_flush", "closing:fp_closing", "flush:fp_both",
                    "close:fp_flush", "close:fp_closing", "close:fp_both",
                    "close:fp_neither"});
    }

    // The binding ends; the endpoint goes
    REQUIRE_NO_ERROR(test.putPipe(*pipe));

    // putPipe's endInstance pass ran inside the request's binding, as
    // its calls did, never as the explicit none; and only for the pass
    REQUIRE(endedIn == std::vector<Text>{Text{binding}});
    REQUIRE(egress::currentBinding().empty());
    REQUIRE_NO_ERROR(test.disconnect());
}

//-----------------------------------------------------------------------------
// Real concurrent calls over real Python nodes (review of #3710 items 2, 3, 4,
// 5, 8 and R392). Two nodes stand on one stack: cc_first keeps its handle
// (self.instance) when it opens, and can have a worker of its own put the pipe
// back from inside that open; cc_last logs its writes and its endInstance, and
// can be slowed in its beginInstance, writes and endInstance. Python threads
// make the nodes' calls through the real handles (BoundCall), and C++ threads
// drive, put back and end the endpoint the way the engine does. Installed like
// the flush pass's nodes above
//-----------------------------------------------------------------------------
namespace concurrent {
namespace py = pybind11;

// The node types, in stack order; each is also its package's name
constexpr const char *kTypes[] = {"cc_first", "cc_last"};

// The nodes. Run again for every section: fresh records each time
constexpr const char *kSource = R"PY(
import importlib.machinery
import sys
import threading
import time
import types

from rocketlib import IGlobalBase, IInstanceBase

log = []      # what the engine called, in order
results = {}  # each use's outcome by name: 'written', or 'refused <type>: <message>'
kept = {}     # the handles the nodes kept
state = {
    'begin_sleep': 0.0, 'write_sleep': 0.0, 'end_sleep': 0.0, 'put_in_open': None, 'touch_in_end': None,
    'endpoint': None, 'first_raw': None, 'last_raw': None, 'touch_target': None, 'cycle': False,
    'touch_last_in_begin': None, 'last_global_sleep': 0.0, 'end_hold': False, 'controls_stop': False,
    'binding_probe': None, 'own_touch_in_end': None, 'begin_hold': False,
}
writing = threading.Event()  # cc_last's writeText has begun
ending = threading.Event()   # cc_last's endInstance has begun
end_gate = threading.Event() # cc_last's endInstance, held (end_hold), is let go
begin_gate = threading.Event() # cc_first's beginInstance, held (begin_hold), is let go
threads = []
held = {}     # pipes Python took (getPipe from Python), by name
counts = {'control': 0}      # cc_last's controls run
cycle_barrier = threading.Barrier(2)  # both nodes inside their beginInstance


def record(name, use):
    # One use, its outcome kept under its name
    try:
        use()
        results[name] = 'written'
    except Exception as e:
        results[name] = 'refused ' + type(e).__name__ + ': ' + str(e)


def in_thread(name, use):
    # One use on a Python thread of its own, started now
    thread = threading.Thread(target=record, args=(name, use))
    thread.start()
    threads.append(thread)


def join():
    # Every thread started so far has ended; one still running after 30 s is
    # kept for a later join, and the join fails rather than going on without it
    while threads:
        thread = threads.pop()
        thread.join(30)
        if thread.is_alive():
            threads.append(thread)
            raise RuntimeError(thread.name + ' did not end in 30 s')


def release_end():
    # cc_last's endInstance, held (end_hold), goes on
    end_gate.set()


def release_begin():
    # cc_first's beginInstance, held (begin_hold), goes on
    begin_gate.set()


def write_kept(name, text):
    # cc_first's kept handle writes on into cc_last, from a thread of its own
    in_thread(name, lambda: kept['first'].writeText(text))


def put_kept(name):
    # cc_first's kept handle is put back on the endpoint, on this thread
    record(name, lambda: state['endpoint'].putPipe(kept['first']))


def hammer_put(name, times):
    # A Python thread puts cc_first's kept handle back, again and again,
    # counting the refusals under the name
    def run():
        refused = 0
        for _ in range(times):
            try:
                state['endpoint'].putPipe(kept['first'])
            except RuntimeError:
                refused += 1
        results[name] = 'refused ' + str(refused)

    in_thread(name + ':thread', run)


def take(name):
    # A pipe taken as a Python holder takes it (data_conn's getPipe)
    held[name] = state['endpoint'].getPipe('none')


def bind_last(name):
    # cc_first's handle on a pipe Python took writes into cc_last, binding it
    held[name].next.writeText('bind')


def put_held_in_thread(result, name):
    # A pipe Python took is put back from a Python thread of its own, the GIL
    # let go inside, as data_conn's request threads put theirs
    in_thread(result, lambda: state['endpoint'].putPipe(held[name]))


def get_in_thread(result):
    # A pipe is taken from a Python thread of its own
    in_thread(result, lambda: held.__setitem__(result, state['endpoint'].getPipe('none')))


def control_loop(name, times):
    # A Python thread runs controls through cc_first's raw instance, as a
    # tool call does, while other pipes are built (review of 262 item 1): at
    # least the given number, and on until the test says the pipes are built
    # (controls_stop), so the controls span the stacks' whole growth
    def run():
        i = 0
        while i < times or not state['controls_stop']:
            state['first_raw'].control('cc_tool', {'n': i})
            i += 1

    in_thread(name, run)


class IGlobal(IGlobalBase):
    def endGlobal(self):
        log.append('endGlobal')


class LastGlobal(IGlobalBase):
    def beginGlobal(self):
        # A cold global build (a model load), as long as the test says
        log.append('global:cc_last:start')
        time.sleep(state['last_global_sleep'])
        log.append('global:cc_last:done')

    def endGlobal(self):
        log.append('endGlobal')


def cycle_touch(name, raw):
    # One builder, inside its node's beginInstance, touches the node the other
    # builds, then waits, its own build still held, until the other's touch
    # has its outcome too (at most 10 s). Each touch's bindWait runs from its
    # own start: a build let go as soon as its touch is refused could free its
    # node within the other touch's bindWait, and that touch would succeed
    cycle_barrier.wait(10)
    record(name, lambda: state[raw].pyInstance)
    until = time.monotonic() + 10
    while time.monotonic() < until and not ('cycle:first' in results and 'cycle:last' in results):
        time.sleep(0.001)


class First(IInstanceBase):
    def beginInstance(self):
        log.append('begin:cc_first:start')
        if state['cycle']:
            # Both nodes are being built, each on its own thread; each then
            # touches the other: a cycle of builders (third round, item 10)
            cycle_touch('cycle:first', 'last_raw')
        if state['touch_last_in_begin']:
            record(state['touch_last_in_begin'], lambda: state['last_raw'].pyInstance)
        if state['begin_hold']:
            begin_gate.wait(10)
        time.sleep(state['begin_sleep'])
        log.append('begin:cc_first:done')

    def endInstance(self):
        log.append('end:cc_first')

    def open(self, obj):
        kept['first'] = self.instance
        if state['put_in_open']:
            # A worker of the node puts back the pipe serving it while the
            # engine drives this open on another thread (R392)
            in_thread(state['put_in_open'], lambda: state['endpoint'].putPipe(self.instance))
            join()


class Last(IInstanceBase):
    def beginInstance(self):
        log.append('begin:cc_last')
        kept['last'] = self.instance
        if state['cycle']:
            cycle_touch('cycle:last', 'first_raw')

    def endInstance(self):
        log.append('end:cc_last:begin')
        if state['binding_probe']:
            # The binding current on the thread ending it, as the C++ egress
            # clients would name it (R396)
            log.append('binding:' + state['binding_probe']())
        ending.set()
        if state['own_touch_in_end']:
            # The node uses its own handle on the thread ending its binding,
            # as an endInstance that flushes through itself does
            # pipeId reads through the handle without binding: binding is refused
            # inside endInstance, as it should be
            record(state['own_touch_in_end'], lambda: kept['last'].pipeId)
        if state['touch_in_end']:
            # A worker the node waits for touches the node while its binding
            # ends (review of 262 item 3); through the raw instance when the
            # test gives one, so the touch reaches the bind itself
            target = state['touch_target'] or kept['last']
            in_thread(state['touch_in_end'], lambda: target.pyInstance)
            join()
        if state['end_hold']:
            end_gate.wait(10)
        time.sleep(state['end_sleep'])
        log.append('end:cc_last:done')

    def control(self, control):
        counts['control'] += 1

    def writeText(self, text):
        log.append('write:' + text)
        writing.set()
        time.sleep(state['write_sleep'])
        log.append('write:' + text + ':done')


def _module(name, **attrs):
    # A module the engine imports by name, holding the given attributes
    module = types.ModuleType(name)
    module.__spec__ = importlib.machinery.ModuleSpec(name, None)
    module.__dict__.update(attrs)
    sys.modules[name] = module
    return module


# The records' package, then one package per node: IGlobal and IInstance submodules
_module(
    'cctest', log=log, results=results, kept=kept, state=state, writing=writing, ending=ending,
    write_kept=write_kept, put_kept=put_kept, join=join, hammer_put=hammer_put, take=take, bind_last=bind_last,
    put_held_in_thread=put_held_in_thread, get_in_thread=get_in_thread, control_loop=control_loop, counts=counts,
    release_end=release_end, release_begin=release_begin,
).__path__ = []
for name, glb, cls in (('cc_first', IGlobal, First), ('cc_last', LastGlobal, Last)):
    _module(name).__path__ = []
    _module(name + '.IGlobal', IGlobal=glb)
    _module(name + '.IInstance', IInstance=cls)
)PY";

// Installs the packages, in a scope of their own
void install() {
    rocketride::python::LockPython lock;
    py::dict scope;
    scope["__name__"] = "cctest_source";
    py::exec(kSource, scope);
}

// The nodes' service definitions, the flush pass's shape
json::Value definitions() {
    json::Value list = json::arrayValue;
    for (const char *type : kTypes) {
        json::Value def = R"({
            "register": "filter", "node": "python", "classType": ["text"],
            "capabilities": [], "lanes": {"text": ["text"]},
            "icon": "data:image/svg+xml;base64,PHN2Zy8+"
        })"_json;
        const std::string label = std::string(type) + ".label";
        def["title"] = type;
        def["protocol"] = _ts(type, "://");
        def["path"] = type;
        def["prefix"] = type;
        def["propertyDefinitions"][label]["type"] = "string";
        def["propertyDefinitions"][label]["title"] = "Label";
        def["properties"].append(label.c_str());
        list.append(def);
    }
    return list;
}

// The records' module, under the GIL the caller holds
py::module_ records() { return py::module_::import("cctest"); }

// Sets one of the nodes' state values
template <typename T>
void setState(const char *key, T value) {
    rocketride::python::LockPython lock;
    records().attr("state")[key] = value;
}

// Sets one of the nodes' state values to None
void setNone(const char *key) {
    rocketride::python::LockPython lock;
    records().attr("state")[key] = py::none();
}

// Hands a filter instance to the nodes raw (not a handle), as a reference the
// test takes back with setNone: its pyInstance reaches bindToGeneration
// itself, and its control reaches cb_control
void setRaw(const char *key, const ServiceInstance &instance) {
    rocketride::python::LockPython lock;
    records().attr("state")[key] =
        py::cast(instance.get(), py::return_value_policy::reference);
}

// Hands the endpoint to the nodes, as the object Python's putPipe is called
// on (a reference: the test owns it, and takes it back with setNone)
void setEndpoint(const ServiceEndpoint &endpoint) {
    rocketride::python::LockPython lock;
    records().attr("state")["endpoint"] =
        py::cast(endpoint.get(), py::return_value_policy::reference);
}

// Calls one of the records' functions with string arguments
template <typename... Args>
void call(const char *function, Args... args) {
    rocketride::python::LockPython lock;
    records().attr(function)(args...);
}

// Waits, at most 10 s, for one of the records' events (Event.wait lets the
// GIL go while it waits)
bool waitFor(const char *event) {
    rocketride::python::LockPython lock;
    return py::cast<bool>(records().attr(event).attr("wait")(10));
}

// The log, copied out in order
std::vector<std::string> logged() {
    rocketride::python::LockPython lock;
    std::vector<std::string> out;
    for (auto item : records().attr("log"))
        out.push_back(py::cast<std::string>(item));
    return out;
}

// How many times the log holds an entry
size_t count(const std::string &entry) {
    auto log = logged();
    return size_t(std::count(log.begin(), log.end(), entry));
}

// Where an entry first is in the log, the log's size if it is not
size_t indexOf(const std::vector<std::string> &log, const std::string &entry) {
    return size_t(std::find(log.begin(), log.end(), entry) - log.begin());
}

// Waits, at most 10 s, until the log holds an entry, at least the given
// number of times
bool waitLogged(const std::string &entry, size_t times = 1) {
    const auto until =
        std::chrono::steady_clock::now() + std::chrono::seconds(10);
    while (std::chrono::steady_clock::now() < until) {
        if (count(entry) >= times) return true;
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    return false;
}

// One use's outcome, "" if it has none yet
std::string result(const char *name) {
    rocketride::python::LockPython lock;
    auto results = records().attr("results");
    return results.contains(name) ? py::cast<std::string>(results[name])
                                  : std::string{};
}

// Waits, at most 10 s, until one use has its outcome
bool waitResult(const char *name) {
    const auto until =
        std::chrono::steady_clock::now() + std::chrono::seconds(10);
    while (std::chrono::steady_clock::now() < until) {
        if (!result(name).empty()) return true;
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    return false;
}

// The controls cc_last has run
int controls() {
    rocketride::python::LockPython lock;
    return py::cast<int>(records().attr("counts")["control"]);
}

// A pipe gate holding a get, once admitted, until the endpoint's end has
// begun, at most 10 s: the end marks every pipe closing under the lock it
// sets the ending mark under, so the get then finds the mark. The given pipe
// is idle, its mark left set by its last put, and is cleared first
std::function<Error()> gateUntilEnding(const ServicePipe &pipe,
                                       std::atomic<bool> &inGate,
                                       std::atomic<bool> &gateDone) {
    pipe->closing = false;
    return [pipe, &inGate, &gateDone]() -> Error {
        inGate = true;
        const auto until =
            std::chrono::steady_clock::now() + std::chrono::seconds(10);
        while (!pipe->closing.load() && std::chrono::steady_clock::now() < until)
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        gateDone = true;
        return {};
    };
}

// Lets cc_last's held endInstance (end_hold) go on; from a guard's exit
// too, so nothing it raises leaves it
void releaseEnd() noexcept {
    try {
        call("release_end");
    } catch (...) {
    }
}

// Lets cc_first's held beginInstance (begin_hold) go on; from a guard's exit
// too, so nothing it raises leaves it
void releaseBegin() noexcept {
    try {
        call("release_begin");
    } catch (...) {
    }
}

// The filter instance of a node on a pipe's stack
ServiceInstance nodeOf(const ServiceEndpoint &endpoint,
                       const ServicePipe &pipe, const char *id) {
    for (auto &filter : endpoint->m_instanceStacks[pipe->pipeId])
        if (filter && std::string(filter->pipeType.id) == id) return filter;
    return {};
}
}  // namespace concurrent

TEST_CASE("store::concurrent calls over Python nodes") {
    using namespace concurrent;
    using PyFilterGlobal = rocketride::store::filter::python::IFilterGlobal;
    using PyFilterInstance = rocketride::store::filter::python::IFilterInstance;
    using rocketride::store::python_base::IPythonGlobalBase;
    using rocketride::store::python_base::IPythonInstanceBase;

    // The nodes: their packages, their definitions for this thread, their
    // factories
    install();
    auto scope = IServices::withCustomServices(definitions());
    REQUIRE_NO_ERROR(scope);
    auto firstGlobal =
        Factory::makeFactory<PyFilterGlobal, IPythonGlobalBase>("cc_first"_itv);
    auto firstInstance =
        Factory::makeFactory<PyFilterInstance, IPythonInstanceBase>(
            "cc_first"_itv);
    auto lastGlobal =
        Factory::makeFactory<PyFilterGlobal, IPythonGlobalBase>("cc_last"_itv);
    auto lastInstance =
        Factory::makeFactory<PyFilterInstance, IPythonInstanceBase>(
            "cc_last"_itv);
    REQUIRE_NO_ERROR(Factory::registerFactory(firstGlobal, firstInstance,
                                              lastGlobal, lastInstance));
    util::Guard deregister{[] {}, [&] {
                               Factory::deregisterFactory(
                                   firstGlobal, firstInstance, lastGlobal,
                                   lastInstance);
                           }};

    // The two nodes ride the task file in stack order
    json::Value taskConfig = json::objectValue;
    for (const char *type : kTypes) {
        json::Value node = json::objectValue;
        node["id"] = type;
        node["provider"] = type;
        node["config"]["label"] = type;
        taskConfig["config"]["service"]["filters"].append(node);
    }

    test::IFilterTest test({"pipe", "bottom"}, taskConfig);
    REQUIRE_NO_ERROR(test.connect());

    // The endpoint, reached as a native source reaches it; one pipe is built
    // here, on this thread, so the threads below reuse it and build none
    auto built = test.getPipe();
    REQUIRE_NO_ERROR(built);
    auto endpoint = (*built)->endpoint;
    REQUIRE_NO_ERROR(test.putPipe(*built));
    setEndpoint(endpoint);
    util::Guard forget{[] {}, [] {
                           for (const char *key : {"endpoint", "first_raw",
                                                   "last_raw", "touch_target"})
                               setNone(key);
                       }};

    // The waits a test shortens, put back whatever the section did
    util::Guard waits{[] {}, [] {
                          IServiceFilterInstance::bindWait =
                              std::chrono::milliseconds(30000);
                          IServiceEndpoint::endRetries = 5;
                          IServiceEndpoint::endWait =
                              std::chrono::milliseconds(5000);
                      }};
    auto entry = test.getDummyEntry("concurrent.txt");

    SECTION("a node's call from a Python thread is waited for by the put, and one started during the pass is refused (R325, review item 5)") {
        setState("write_sleep", 0.5);
        setState("end_sleep", 0.5);
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);
        ServicePipe held = *pipe;

        // One object through both nodes: cc_first keeps its handle
        REQUIRE_NO_ERROR(held->open(entry));
        REQUIRE_NO_ERROR(held->close());

        // A Python thread writes through the kept handle (a real BoundCall,
        // counted in flight) into cc_last, which holds the write 0.5 s
        call("write_kept", "late-write", "late");
        REQUIRE(waitFor("writing"));

        // The put, on a thread of its own, waits for the write before its
        // pass. During the pass (cc_last's endInstance is held until the
        // test lets it go) a second Python thread writes through the same
        // handle: counted in after the put's last wait, it is refused by the
        // binding's ending mark (live), never let into a node the pass is
        // ending. Its outcome is in before the pass goes on, so it was
        // refused in the pass, not by a put that had already returned
        setState("end_hold", true);
        Error putResult;
        std::thread put([&] { putResult = endpoint->putPipe(held); });
        util::Guard joinPut{[] {}, [&] {
                                releaseEnd();
                                if (put.joinable()) put.join();
                            }};
        REQUIRE(waitFor("ending"));
        call("write_kept", "write-in-pass", "pass");
        REQUIRE(waitResult("write-in-pass"));
        releaseEnd();
        put.join();
        call("join");

        REQUIRE_NO_ERROR(putResult);
        REQUIRE(result("late-write") == "written");
        REQUIRE(result("write-in-pass").find("refused RuntimeError") == 0);
        REQUIRE(result("write-in-pass").find("belongs to a call that has finished") !=
                std::string::npos);

        // The late write ended before the pass reached cc_last (the put
        // waited for it); the refused one reached no node
        auto log = logged();
        REQUIRE(indexOf(log, "write:late:done") <
                indexOf(log, "end:cc_last:begin"));
        REQUIRE(indexOf(log, "end:cc_last:begin") < log.size());
        REQUIRE(indexOf(log, "write:pass") == log.size());
        REQUIRE_FALSE(held->busy.load());
    }

    SECTION("a put in progress when the endpoint ends finishes first; nothing is ended under it (review item 2)") {
        setState("end_sleep", 0.5);
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);
        ServicePipe held = *pipe;
        REQUIRE_NO_ERROR(held->open(entry));
        REQUIRE_NO_ERROR(held->close());

        // A holder puts the pipe back on its own thread (as data_conn's
        // request threads do, the GIL released) and the task ends while its
        // pass is in cc_last's endInstance. Before, the end ran under the
        // put: it ended the globals, so endGlobal ran inside the put's
        // endInstance, and the put then released a slot of a freed global
        Error putResult;
        std::thread put([&] { putResult = endpoint->putPipe(held); });
        util::Guard joinPut{[] {}, [&] {
                                if (put.joinable()) put.join();
                            }};
        REQUIRE(waitLogged("end:cc_last:begin"));
        REQUIRE_NO_ERROR(test.disconnect());
        put.join();

        REQUIRE_NO_ERROR(putResult);
        auto log = logged();
        REQUIRE(indexOf(log, "end:cc_last:done") < log.size());
        REQUIRE(indexOf(log, "endGlobal") < log.size());
        REQUIRE(indexOf(log, "end:cc_last:done") < indexOf(log, "endGlobal"));
        REQUIRE(endpoint->m_instanceStacks.empty());

        // Ended: a put or a get after it is refused
        REQUIRE_ERROR(endpoint->putPipe(held), Ec::InvalidCommand,
                      "not open");
    }

    SECTION("a getPipe in progress when the endpoint ends is refused, and nothing is handed out (review item 2)") {
        // The get is held inside, after its admission, by the pipe gate,
        // until the end has begun
        std::atomic<bool> inGate{false};
        std::atomic<bool> gateDone{false};
        util::Guard noGate{[] {}, [] { IServiceEndpoint::pipeGate = nullptr; }};
        IServiceEndpoint::pipeGate = gateUntilEnding(*built, inGate, gateDone);

        // Before, the end did not wait for it: it took the stacks down while
        // the get stamped the free pipe (clearing the closing mark the end
        // had set) and handed it out of an endpoint being freed
        bool gotPipe = false;
        Error getError;
        std::atomic<bool> getReturned{false};
        std::thread get([&] {
            auto got = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
            if (got)
                gotPipe = true;
            else
                getError = got.ccode();
            getReturned = true;
        });
        util::Guard joinGet{[] {}, [&] {
                                if (get.joinable()) get.join();
                            }};

        // The get in the gate, or returned before it (then reported), at
        // most 10 s
        const auto until =
            std::chrono::steady_clock::now() + std::chrono::seconds(10);
        while (!inGate.load() && !getReturned.load() &&
               std::chrono::steady_clock::now() < until)
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        if (!inGate.load() && getReturned.load()) {
            get.join();
            FAIL("the get returned before the pipe gate; it "
                 << (gotPipe ? "got a pipe" : "was refused"));
        }
        REQUIRE(inGate.load());
        REQUIRE_NO_ERROR(test.disconnect());
        const bool waited = gateDone.load();
        get.join();

        REQUIRE(waited);
        REQUIRE_FALSE(gotPipe);
        REQUIRE(getError.message().contains("The endpoint is ending"));
        REQUIRE(endpoint->m_instanceStacks.empty());
    }

    SECTION("a take of the quarantine that read a mark since moved on takes nothing (review item 8, the exchange)") {
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);
        ServicePipe held = *pipe;

        // This binding's put quarantined the pipe; its last call counts out
        // and reads the mark. Before its exchange, another thread moves the
        // mark on: the pipe was given back, handed out again and quarantined
        // under the next binding. The stale take must take nothing
        held->closing = true;
        const uint64_t first = held->generation.load();
        held->quarantinedGeneration = first;
        util::Guard noHook{[] {}, [] {
                               IServiceFilterInstancePipe::
                                   takeQuarantineBeforeExchange = nullptr;
                           }};
        IServiceFilterInstancePipe::takeQuarantineBeforeExchange =
            [](IServiceFilterInstancePipe &taking) {
                std::thread other([&taking] {
                    taking.quarantinedGeneration = 0;
                    ++taking.generation;
                    taking.quarantinedGeneration = taking.generation.load();
                });
                other.join();
            };
        REQUIRE_FALSE(held->takeQuarantine());
        REQUIRE(held->quarantinedGeneration.load() == first + 1);

        // The later binding's own last call takes its mark, once
        IServiceFilterInstancePipe::takeQuarantineBeforeExchange = nullptr;
        REQUIRE(held->takeQuarantine());
        REQUIRE(held->quarantinedGeneration.load() == 0);
        REQUIRE_FALSE(held->takeQuarantine());
        endpoint->releasePipe(held);
    }

    SECTION("a node's worker cannot put back the pipe a C++ driver holds, inside a lane or between lanes (R392)") {
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);
        ServicePipe held = *pipe;
        auto firstNode = nodeOf(endpoint, held, "cc_first");
        REQUIRE(firstNode);

        // This thread drives the open, as pipetask's processItem does; from
        // inside it, a worker of cc_first puts back the pipe through the
        // node's own handle. Not this thread's chain (InChain is per
        // thread), so before, it passed: the slot was freed under the
        // driver for the next getPipe, another processItem thread's or a
        // node's self.getPipe(), and this driver's next lane bound the nodes
        // under that binding
        setState("put_in_open", "put-from-worker-in-the-lane");
        REQUIRE_NO_ERROR(held->open(entry));
        REQUIRE(result("put-from-worker-in-the-lane").find("refused RuntimeError") == 0);
        REQUIRE(held->busy.load());
        REQUIRE(firstNode->isBound());

        // Between the driver's lanes nothing drives the pipe, and the put is
        // still refused: the binding is the C++ driver's to put back
        setNone("put_in_open");
        call("put_kept", "put-between-lanes");
        REQUIRE(result("put-between-lanes").find("refused RuntimeError") == 0);
        REQUIRE(result("put-between-lanes").find("not taken by a getPipe from Python") !=
                std::string::npos);
        REQUIRE(held->busy.load());
        REQUIRE(firstNode->isBound());

        // The driver's own put ends the binding once
        REQUIRE_NO_ERROR(held->close());
        REQUIRE_NO_ERROR(endpoint->putPipe(held));
        REQUIRE(count("end:cc_first") == 1);
        REQUIRE_FALSE(held->busy.load());
    }

    SECTION("a binding Python took is not put back while another thread drives its chain (R392, the driving count)") {
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);
        ServicePipe held = *pipe;

        // Taken as Python's getPipe takes it, and driven by this thread
        // through a raw instance's lane (not a handle: not counted in
        // flight, so putPipe would not wait for it)
        held->pythonGeneration = held->generation.load();
        setState("put_in_open", "put-while-driven");
        REQUIRE_NO_ERROR(held->open(entry));
        REQUIRE(result("put-while-driven").find("refused RuntimeError") == 0);
        REQUIRE(result("put-while-driven").find("another thread is inside this pipe's chain") !=
                std::string::npos);
        REQUIRE(held->busy.load());
        REQUIRE(held->driving.load() == 0);
        // The refused put gave its claim back: the binding is not marked
        // as being put back, so the put below is its one put
        REQUIRE(held->putGeneration.load() != held->generation.load());

        // Once the lane has returned nothing drives it: the put through the
        // kept handle is the binding's one put
        setNone("put_in_open");
        call("put_kept", "put-after-the-lane");
        REQUIRE(result("put-after-the-lane") == "written");
        REQUIRE_FALSE(held->busy.load());
        REQUIRE(count("end:cc_first") == 1);
    }

    SECTION("a node touched first by a thread that finds it being built waits until it is whole (review item 4)") {
        setState("begin_sleep", 0.3);
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);
        ServicePipe held = *pipe;
        auto firstNode = nodeOf(endpoint, held, "cc_first");
        REQUIRE(firstNode);

        // One thread binds cc_first and is inside its beginInstance; a
        // second touches it then. Before, the second found the generation
        // recorded and went on with a node still being built (or, both
        // looking before either stored, built it twice)
        std::atomic<int> failed{0};
        std::atomic<bool> wholeOnReturn{true};
        const auto touch = [&] {
            if (firstNode->bindToGeneration()) failed++;
            if (!count("begin:cc_first:done")) wholeOnReturn = false;
        };
        std::thread a(touch);
        util::Guard joinA{[] {}, [&] {
                              if (a.joinable()) a.join();
                          }};
        REQUIRE(waitLogged("begin:cc_first:start"));
        std::thread b(touch);
        a.join();
        b.join();

        REQUIRE(failed.load() == 0);
        REQUIRE(wholeOnReturn.load());
        REQUIRE(count("begin:cc_first:start") == 1);
        REQUIRE_NO_ERROR(endpoint->putPipe(held));
        REQUIRE(count("end:cc_first") == 1);
    }

    SECTION(
        "a thread building nothing that waits past the bind wait for a node's "
        "build says so once, and still completes") {
        // The build is held until the waiter has said so, well past the
        // (shortened) bind wait: the waiter says so once, never times out,
        // and returns with the node whole once the build is let go
        IServiceFilterInstance::bindWait = std::chrono::milliseconds(100);
        setState("begin_hold", true);
        std::atomic<int> said{0};
        Text saidFor;
        IServiceFilterInstance::longBuildWaitSaid = [&](const Text &node) {
            said++;
            saidFor = node;
        };
        util::Guard noHook{[] {}, [] {
                               IServiceFilterInstance::longBuildWaitSaid = {};
                           }};
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);
        ServicePipe held = *pipe;
        auto firstNode = nodeOf(endpoint, held, "cc_first");
        REQUIRE(firstNode);

        // One thread builds cc_first; another, building nothing, touches it
        // meanwhile and waits for the build
        Error builderResult;
        std::thread builder(
            [&] { builderResult = firstNode->bindToGeneration(); });
        util::Guard joinBuilder{[] {},
                                [&] {
                                    releaseBegin();
                                    if (builder.joinable()) builder.join();
                                }};
        REQUIRE(waitLogged("begin:cc_first:start"));
        Error waiterResult;
        std::thread waiter(
            [&] { waiterResult = firstNode->bindToGeneration(); });
        util::Guard joinWaiter{[] {},
                               [&] {
                                   releaseBegin();
                                   if (waiter.joinable()) waiter.join();
                               }};

        // The build is still held when the waiter says so: it waited past
        // the bind wait, not for a build that happened to end
        const auto deadline =
            std::chrono::steady_clock::now() + std::chrono::seconds(5);
        while (said.load() == 0 && std::chrono::steady_clock::now() < deadline)
            std::this_thread::sleep_for(std::chrono::milliseconds(5));
        REQUIRE(said.load() == 1);
        REQUIRE(count("begin:cc_first:done") == 0);

        releaseBegin();
        waiter.join();
        builder.join();
        REQUIRE_NO_ERROR(waiterResult);
        REQUIRE_NO_ERROR(builderResult);
        REQUIRE(count("begin:cc_first:done") == 1);

        REQUIRE(said.load() == 1);
        REQUIRE(saidFor == Text{"cc_first"});
        REQUIRE_NO_ERROR(endpoint->putPipe(held));
    }

    SECTION("a thread building nothing that waits for a node's build within the bind wait says nothing") {
        IServiceFilterInstance::bindWait = std::chrono::milliseconds(5000);
        setState("begin_sleep", 0.3);
        std::atomic<int> said{0};
        IServiceFilterInstance::longBuildWaitSaid = [&](const Text &) { said++; };
        util::Guard noHook{[] {}, [] {
                               IServiceFilterInstance::longBuildWaitSaid = {};
                           }};
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);
        ServicePipe held = *pipe;
        auto firstNode = nodeOf(endpoint, held, "cc_first");
        REQUIRE(firstNode);

        std::thread builder([&] { (void)firstNode->bindToGeneration(); });
        util::Guard joinBuilder{[] {}, [&] {
                                    if (builder.joinable()) builder.join();
                                }};
        REQUIRE(waitLogged("begin:cc_first:start"));
        REQUIRE_NO_ERROR(firstNode->bindToGeneration());
        builder.join();

        REQUIRE(said.load() == 0);
        REQUIRE_NO_ERROR(endpoint->putPipe(held));
    }

    SECTION("two threads racing the first touch of a node build it once, binding after binding (review item 4)") {
        // Released together on every binding: both look, then bind
        constexpr int kBindings = 50;
        for (int i = 0; i < kBindings; i++) {
            auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
            REQUIRE_NO_ERROR(pipe);
            ServicePipe held = *pipe;
            auto lastNode = nodeOf(endpoint, held, "cc_last");
            REQUIRE(lastNode);

            std::atomic<int> ready{0};
            std::atomic<bool> go{false};
            std::atomic<int> failed{0};
            const auto touch = [&] {
                ready++;
                while (!go.load()) std::this_thread::yield();
                if (lastNode->bindToGeneration()) failed++;
            };
            std::thread a(touch);
            std::thread b(touch);
            while (ready.load() < 2) std::this_thread::yield();
            go = true;
            a.join();
            b.join();
            REQUIRE(failed.load() == 0);
            REQUIRE_NO_ERROR(endpoint->putPipe(held));
        }

        // One beginInstance and one endInstance per binding: never a node
        // built twice, its first IInstance dropped and its slot's hold leaked
        REQUIRE(count("begin:cc_last") == kBindings);
        REQUIRE(count("end:cc_last:begin") == kBindings);
    }

    SECTION("a put from a Python thread, the GIL let go, racing the endpoint's end finishes first (review item 2, real Python holder)") {
        setState("end_sleep", 0.5);

        // Taken as data_conn takes it, and cc_last bound through it
        call("take", "request");
        call("bind_last", "request");
        REQUIRE(count("begin:cc_last") == 1);

        // Put back from a Python thread of its own (the binding releases the
        // GIL for the put, as data_conn's request threads do), and the task
        // ends while the put's pass is in cc_last's endInstance
        call("put_held_in_thread", "put-racing-the-end", "request");
        REQUIRE(waitLogged("end:cc_last:begin"));
        REQUIRE_NO_ERROR(test.disconnect());
        call("join");

        REQUIRE(result("put-racing-the-end") == "written");
        auto log = logged();
        REQUIRE(indexOf(log, "end:cc_last:done") < log.size());
        REQUIRE(indexOf(log, "endGlobal") < log.size());
        REQUIRE(indexOf(log, "end:cc_last:done") < indexOf(log, "endGlobal"));
        REQUIRE(endpoint->m_instanceStacks.empty());
    }

    SECTION("a getPipe from a Python thread racing the endpoint's end is refused (review item 2, real Python holder)") {
        std::atomic<bool> inGate{false};
        std::atomic<bool> gateDone{false};
        util::Guard noGate{[] {}, [] { IServiceEndpoint::pipeGate = nullptr; }};
        IServiceEndpoint::pipeGate = gateUntilEnding(*built, inGate, gateDone);

        // The get in the gate, or returned before it (then reported), at
        // most 10 s
        call("get_in_thread", "get-racing-the-end");
        const auto until =
            std::chrono::steady_clock::now() + std::chrono::seconds(10);
        while (!inGate.load() && result("get-racing-the-end").empty() &&
               std::chrono::steady_clock::now() < until)
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        if (!inGate.load() && !result("get-racing-the-end").empty()) {
            call("join");
            FAIL("the get returned before the pipe gate: "
                 << result("get-racing-the-end"));
        }
        REQUIRE(inGate.load());
        REQUIRE_NO_ERROR(test.disconnect());
        const bool waited = gateDone.load();
        call("join");

        REQUIRE(waited);
        REQUIRE(result("get-racing-the-end").find("refused") == 0);
        REQUIRE(result("get-racing-the-end").find("The endpoint is ending") !=
                std::string::npos);
        REQUIRE(endpoint->m_instanceStacks.empty());
    }

    SECTION("the chain marks: a driver counts once per thread, a handle's call and what it nests count nothing (R392's marks)") {
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);
        ServicePipe held = *pipe;
        REQUIRE(held->driving.load() == 0);

        // A call through a handle is counted in flight, so it and the lanes
        // it nests count nothing on driving: the holder's own put waits for
        // it rather than being refused
        _block() {
            InChain handleCall{held, InChain::Kind::Call};
            REQUIRE(InChain::isInside(held.get()));
            REQUIRE(held->driving.load() == 0);
            InChain lane{held, InChain::Kind::Driver};
            REQUIRE(held->driving.load() == 0);
        }

        // A driver counts its thread once, however deep its lanes nest; a
        // driver on another thread counts that thread too, and is not inside
        // this thread's chain until it marks its own
        _block() {
            InChain lane{held, InChain::Kind::Driver};
            REQUIRE(held->driving.load() == 1);
            _block() {
                InChain nested{held, InChain::Kind::Driver};
                REQUIRE(held->driving.load() == 1);
            }
            std::atomic<bool> insideBefore{true};
            std::atomic<int> seen{-1};
            std::thread other([&] {
                insideBefore = InChain::isInside(held.get());
                InChain theirs{held, InChain::Kind::Driver};
                seen = held->driving.load();
            });
            other.join();
            REQUIRE_FALSE(insideBefore.load());
            REQUIRE(seen.load() == 2);
            REQUIRE(held->driving.load() == 1);
        }
        REQUIRE(held->driving.load() == 0);
        REQUIRE_FALSE(InChain::isInside(held.get()));
        REQUIRE_NO_ERROR(endpoint->putPipe(held));
    }

    SECTION("innermostPipeScope tracks relative nesting across InChain and EndingScope") {
        auto pipeA = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        auto pipeB = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipeA);
        REQUIRE_NO_ERROR(pipeB);
        ServicePipe heldA = *pipeA;
        ServicePipe heldB = *pipeB;
        REQUIRE(innermostPipeScope() == nullptr);

        _block() {
            InChain chainA{heldA, InChain::Kind::Driver};
            REQUIRE(innermostPipeScope() == heldA.get());

            _block() {
                EndingScope endB{heldB.get(), heldB->generation.load()};
                REQUIRE(innermostPipeScope() == heldB.get());

                _block() {
                    InChain nestedA{heldA, InChain::Kind::Call};
                    REQUIRE(innermostPipeScope() == heldA.get());
                }
                REQUIRE(innermostPipeScope() == heldB.get());
            }
            REQUIRE(innermostPipeScope() == heldA.get());
        }
        REQUIRE(innermostPipeScope() == nullptr);
        REQUIRE_NO_ERROR(endpoint->putPipe(heldB));
        REQUIRE_NO_ERROR(endpoint->putPipe(heldA));
    }

    SECTION("a worker hammering a put of a C++ driver's pipe never ends it, inside a lane or between lanes (R392's check-then-act)") {
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);
        ServicePipe held = *pipe;

        // cc_first keeps its handle on the first open; a Python thread then
        // puts it back 2000 times while this thread drives 200 objects
        // through, open and close each: between two lanes driving is 0,
        // and a check of it alone would let a put through there
        REQUIRE_NO_ERROR(held->open(entry));
        REQUIRE_NO_ERROR(held->close());
        call("hammer_put", "hammered", 2000);
        for (int i = 0; i < 200; i++) {
            auto object = test.getDummyEntry("hammered.txt");
            REQUIRE_NO_ERROR(held->open(object));
            REQUIRE_NO_ERROR(held->close());
        }
        call("join");

        // Every put refused, nothing of the binding ended, the slot still
        // the driver's; its own put ends it once
        REQUIRE(result("hammered") == "refused 2000");
        REQUIRE(count("end:cc_first") == 0);
        REQUIRE(held->busy.load());
        REQUIRE_NO_ERROR(endpoint->putPipe(held));
        REQUIRE(count("end:cc_first") == 1);
    }

    SECTION("a filter read from a pipe's stack while other pipes are built is never read from a moved stack (review of 262 item 1)") {
        // Where cc_first stands on slot 0
        size_t firstAt = 0;
        while (auto filter = endpoint->stackFilter(0, firstAt)) {
            if (std::string(filter->pipeType.id) == "cc_first") break;
            firstAt++;
        }
        REQUIRE(endpoint->stackFilter(0, firstAt));

        // A thread reads it over and over, as a control or
        // getControllerNodeIds reads its stack, while this one takes 200
        // pipes at once: every one past the first is built and pushed,
        // moving the stacks again and again
        //
        // The callers themselves race too: cc_first on slot 0 is made a
        // controller of cc_last (the table bindFilters builds from a
        // pipeline's invoke connections), and getControllerNodeIds and a
        // control run through it, the control from a Python thread through
        // the raw instance as a tool call runs it
        size_t lastAt = firstAt + 1;
        while (auto filter = endpoint->stackFilter(0, lastAt)) {
            if (std::string(filter->pipeType.id) == "cc_last") break;
            lastAt++;
        }
        auto firstNode = endpoint->stackFilter(0, firstAt);
        REQUIRE(endpoint->stackFilter(0, lastAt));
        auto slot0 = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(slot0);
        REQUIRE((*slot0)->pipeId == 0);
        firstNode->controller["cc_tool"] = {int(lastAt)};
        setRaw("first_raw", firstNode);

        std::atomic<bool> stop{false};
        std::atomic<int> reads{0};
        std::atomic<int> wrong{0};
        std::thread reader([&] {
            while (!stop.load()) {
                auto filter = endpoint->stackFilter(0, firstAt);
                if (!filter || std::string(filter->pipeType.id) != "cc_first")
                    wrong++;
                std::string type = "cc_tool";
                try {
                    if (firstNode->cb_getControllerNodeIds(type) !=
                        std::vector<std::string>{"cc_last"})
                        wrong++;
                } catch (...) {
                    wrong++;
                }
                reads++;
            }
        });
        util::Guard stopAll{[] {}, [&] {
                                stop = true;
                                if (reader.joinable()) reader.join();
                                try {
                                    setState("controls_stop", true);
                                } catch (...) {
                                }
                            }};

        // The reader has read once before any pipe is taken. Nothing else
        // made this thread wait for it: on a loaded machine the new thread
        // first ran after all of the work below, read nothing while the
        // stacks moved, and the count below was 0
        {
            const auto until =
                std::chrono::steady_clock::now() + std::chrono::seconds(10);
            while (reads.load() == 0 &&
                   std::chrono::steady_clock::now() < until)
                std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
        REQUIRE(reads.load() > 0);

        // The controls span the growth: one has run before the first pipe
        // is built, and one after the last, before they are stopped (the
        // loop runs at least 300, as a stress)
        const auto waitControls = [](int above) {
            const auto until =
                std::chrono::steady_clock::now() + std::chrono::seconds(10);
            while (controls() <= above &&
                   std::chrono::steady_clock::now() < until)
                std::this_thread::sleep_for(std::chrono::milliseconds(1));
            return controls() > above;
        };
        call("control_loop", "controls", 300);
        REQUIRE(waitControls(0));
        std::vector<ServicePipe> taken;
        for (int i = 0; i < 199; i++) {
            auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
            REQUIRE_NO_ERROR(pipe);
            taken.push_back(*pipe);
        }
        REQUIRE(waitControls(controls()));
        setState("controls_stop", true);
        call("join");
        stop = true;
        reader.join();
        taken.push_back(*slot0);

        REQUIRE(reads.load() > 0);
        REQUIRE(wrong.load() == 0);
        REQUIRE(result("controls") == "written");
        REQUIRE(controls() >= 300);
        REQUIRE(endpoint->getPipeCount() == 200);
        REQUIRE_FALSE(endpoint->stackFilter(200, 0));
        for (auto &pipe : taken) REQUIRE_NO_ERROR(endpoint->putPipe(pipe));
    }

    SECTION("an end a call in flight leaves whole is retried, and finishes once the call ends (review of 262 item 2)") {
        // A Python thread's write through cc_first's kept handle is held in
        // cc_last for 7 s: past the end's 5 s wait
        setState("write_sleep", 7.0);
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);
        ServicePipe held = *pipe;
        REQUIRE_NO_ERROR(held->open(entry));
        REQUIRE_NO_ERROR(held->close());
        call("write_kept", "long-write", "long");
        REQUIRE(waitFor("writing"));

        // The owner's end: the first gives up at 5 s and leaves it whole, the
        // retry waits again and finishes once the write has counted out.
        // Before, the owner dropped it after the first, and no endInstance,
        // endGlobal or node endEndpoint ever ran
        const auto started = std::chrono::steady_clock::now();
        auto ended = endpoint->endEndpointRetrying();
        const auto took = std::chrono::steady_clock::now() - started;
        call("join");

        REQUIRE_NO_ERROR(ended);
        REQUIRE(took >= std::chrono::seconds(5));
        REQUIRE(result("long-write") == "written");
        REQUIRE(count("write:long:done") == 1);
        REQUIRE(count("end:cc_first") == 1);
        REQUIRE(count("end:cc_last:begin") == 1);
        REQUIRE(count("endGlobal") >= 1);
        REQUIRE(endpoint->m_instanceStacks.empty());
        REQUIRE(endpoint->config.openMode == OPEN_MODE::NONE);
    }

    SECTION("a node's endInstance waiting on a worker that touches the node is never held by the bind lock (review of 262 item 3)") {
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);
        ServicePipe held = *pipe;

        // cc_last bound through cc_first's kept handle
        REQUIRE_NO_ERROR(held->open(entry));
        REQUIRE_NO_ERROR(held->close());
        call("write_kept", "bind-last", "x");
        call("join");
        auto lastNode = nodeOf(endpoint, held, "cc_last");
        REQUIRE(lastNode);
        REQUIRE(lastNode->isBound());

        // Its binding ends here, as putPipe()'s pass ends it (the ending
        // marks on the pipe are the pass's), and its endInstance starts a
        // worker that touches the node through its raw instance, then waits
        // for it. Before, the end held the bind lock across endInstance: the
        // worker waited on the lock and the end on the worker. Now the
        // worker is refused at once, by the pass's mark, before any wait
        held->endingThread = std::this_thread::get_id();
        held->endingGeneration = held->generation.load();
        setRaw("touch_target", lastNode);
        setState("touch_in_end", "touch-in-end");
        const auto started = std::chrono::steady_clock::now();
        auto released = lastNode->releaseBinding();
        const auto took = std::chrono::steady_clock::now() - started;
        setNone("touch_in_end");
        setNone("touch_target");
        held->endingGeneration = 0;

        REQUIRE_NO_ERROR(released);
        REQUIRE(took < std::chrono::seconds(10));
        REQUIRE(result("touch-in-end").find("refused") == 0);
        REQUIRE(result("touch-in-end").find("The binding is being ended") !=
                std::string::npos);
        REQUIRE_FALSE(lastNode->isBound());
        REQUIRE_NO_ERROR(endpoint->putPipe(held));
    }

    SECTION("a builder waiting on a node another thread builds is not timed out by a slow build, nor by a cold global (third round, item 1)") {
        // Waits shortened, so a timed wait would show at once
        IServiceFilterInstance::bindWait = std::chrono::milliseconds(200);
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);
        ServicePipe held = *pipe;
        auto firstNode = nodeOf(endpoint, held, "cc_first");
        auto lastNode = nodeOf(endpoint, held, "cc_last");
        REQUIRE(firstNode);
        REQUIRE(lastNode);
        setRaw("last_raw", lastNode);

        // Thread a builds cc_last, its global built cold for 1.5 s (a model
        // load). Thread b builds cc_first, whose beginInstance touches
        // cc_last meanwhile: b is a builder waiting on a builder, the one
        // wait that is timed, yet not while the holder builds the global
        setState("last_global_sleep", 1.5);
        setState("touch_last_in_begin", "first-touches-last");
        std::atomic<int> failed{0};
        std::thread a([&] {
            if (lastNode->bindToGeneration()) failed++;
        });
        util::Guard joinA{[] {}, [&] {
                              if (a.joinable()) a.join();
                          }};
        REQUIRE(waitLogged("global:cc_last:start"));
        std::thread b([&] {
            if (firstNode->bindToGeneration()) failed++;
        });
        a.join();
        b.join();
        REQUIRE(failed.load() == 0);
        REQUIRE(result("first-touches-last") == "written");

        // A toucher that builds nothing waits out a slow beginInstance
        // past bindWait too (the waiter of review item 4's section, timed
        // short here)
        REQUIRE_NO_ERROR(endpoint->putPipe(held));
        setNone("touch_last_in_begin");
        setState("begin_sleep", 0.6);
        auto again = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(again);
        std::thread c([&] {
            if (firstNode->bindToGeneration()) failed++;
        });
        util::Guard joinC{[] {}, [&] {
                              if (c.joinable()) c.join();
                          }};

        // This generation's build begun (the second start logged: the first
        // phase logged one), so d finds it being built and waits
        REQUIRE(waitLogged("begin:cc_first:start", 2));
        std::atomic<bool> wholeOnReturn{false};
        std::thread d([&] {
            if (firstNode->bindToGeneration()) failed++;
            wholeOnReturn = count("begin:cc_first:done") >= 2;
        });
        c.join();
        d.join();
        REQUIRE(failed.load() == 0);
        REQUIRE(wholeOnReturn.load());
        REQUIRE(count("begin:cc_first:start") == 2);
        REQUIRE_NO_ERROR(endpoint->putPipe(*again));
    }

    SECTION("two builders each touching the node the other builds fail those touches after bindWait, and both nodes are built (third round, items 1 and 10)") {
        IServiceFilterInstance::bindWait = std::chrono::milliseconds(300);
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);
        ServicePipe held = *pipe;
        auto firstNode = nodeOf(endpoint, held, "cc_first");
        auto lastNode = nodeOf(endpoint, held, "cc_last");
        setRaw("first_raw", firstNode);
        setRaw("last_raw", lastNode);
        setState("cycle", true);

        // Each thread holds its node's bind lock inside beginInstance and
        // waits for the other's: a cycle. Both waiters are builders, so both
        // waits are timed, and the cycle breaks (Ec::Timeout) instead of
        // holding both threads for ever. Each builder holds its build until
        // both touches have their outcome (cycle_touch): each bindWait runs
        // from its own touch, so a build let go at its touch's refusal could
        // free its node within the other's bindWait, and that touch succeed
        std::atomic<int> failed{0};
        const auto started = std::chrono::steady_clock::now();
        std::thread a([&] {
            if (firstNode->bindToGeneration()) failed++;
        });
        std::thread b([&] {
            if (lastNode->bindToGeneration()) failed++;
        });
        a.join();
        b.join();
        const auto took = std::chrono::steady_clock::now() - started;
        setState("cycle", false);

        REQUIRE(failed.load() == 0);
        REQUIRE(firstNode->isBound());
        REQUIRE(lastNode->isBound());
        for (const char *name : {"cycle:first", "cycle:last"}) {
            INFO(name);
            REQUIRE(result(name).find("refused") == 0);
            REQUIRE(result(name).find("a cycle of builders") !=
                    std::string::npos);
        }
        REQUIRE(took >= std::chrono::milliseconds(300));
        REQUIRE(took < std::chrono::seconds(10));
        REQUIRE_NO_ERROR(endpoint->putPipe(held));
    }

    SECTION("an end whose call never finishes in its retries is left whole, its pipes refused, until a later end finishes it (third round, items 7 and 10)") {
        IServiceEndpoint::endWait = std::chrono::milliseconds(200);
        IServiceEndpoint::endRetries = 2;
        setState("write_sleep", 3.0);
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);
        ServicePipe held = *pipe;
        REQUIRE_NO_ERROR(held->open(entry));
        REQUIRE_NO_ERROR(held->close());
        call("write_kept", "outlives-the-retries", "outlives");
        REQUIRE(waitFor("writing"));

        // Three ends of 200 ms each: the write outlives them all
        auto ended = endpoint->endEndpointRetrying();
        REQUIRE_ERROR(ended, Ec::Timeout, "The endpoint was not ended");
        REQUIRE(endpoint->config.openMode != OPEN_MODE::NONE);
        REQUIRE_FALSE(endpoint->m_instanceStacks.empty());
        REQUIRE(count("endGlobal") == 0);
        REQUIRE_ERROR(endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE),
                      Ec::InvalidCommand, "The endpoint is ending");

        // The write ends; the next end finishes it all
        call("join");
        REQUIRE(result("outlives-the-retries") == "written");
        REQUIRE_NO_ERROR(endpoint->endEndpointRetrying());
        REQUIRE(endpoint->m_instanceStacks.empty());
        REQUIRE(count("endGlobal") >= 1);
    }

    // A binding still being built when putPipe's pass reaches it, ended by
    // the pipe's last call on a thread working for another request: the end
    // runs in the binding the pass recorded with it, the request's
    // when the pipe had a caller, the explicit none when it had none, never
    // the binding of the thread that counts out. bindingId empty: no caller
    const auto deferredEnd = [&](const std::string &bindingId) {
        const std::string otherId = "fedcba9876543210fedcba9876543210";
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);
        ServicePipe held = *pipe;
        // What this section needs is the pipe's BINDING, which putPipe's pass
        // reads and records with the deferral — not a caller. Setting a
        // caller also keys the node's global slot by that caller
        // (IPythonGlobalBase::acquireSlot: the key is the control, the
        // caller's org and user, and the configuration's fingerprint), and a
        // caller carrying a controlId but none of the
        // configuration an open carries left the cold build stalling in that
        // path with its error swallowed, so the section never reached its
        // deferred end. The binding alone is the one difference between this
        // section and the no-caller one, which is what they are here to tell
        // apart
        if (!bindingId.empty()) held->setBinding(Text{bindingId});
        auto lastNode = nodeOf(endpoint, held, "cc_last");
        REQUIRE(lastNode);

        // cc_last's endInstance logs the binding current as it runs
        {
            rocketride::python::LockPython lock;
            records().attr("state")["binding_probe"] = py::cpp_function(
                [] { return std::string(egress::currentBinding()); });
        }
        util::Guard noProbe{[] {}, [] { setNone("binding_probe"); }};

        // A call counted in on the pipe (as a worker's BoundCall is) builds
        // cc_last, its global cold for 8 s: past the put's waits for it
        // (the shortened end wait does not apply; putPipe keeps its 5 s), so
        // the put reaches its pass with the build still holding the lock
        setState("last_global_sleep", 8.0);
        held->inflight.fetch_add(1);
        std::thread builder([&] {
            (void)lastNode->bindToGeneration();
        });
        util::Guard joinBuilder{[] {}, [&] {
                                    if (builder.joinable()) builder.join();
                                }};
        REQUIRE(waitLogged("global:cc_last:start"));

        // The put: the pass gives the build a second, records cc_last, and
        // keeps the pipe back (quarantined) instead of handing it out with
        // cc_last bound to this binding
        REQUIRE_NO_ERROR(endpoint->putPipe(held));
        REQUIRE(held->busy.load());
        REQUIRE(held->hasUnended());
        REQUIRE(count("end:cc_last:begin") == 0);

        // The build ends, the call counts out as BoundCall does: the record
        // is ended, then the pipe goes back. The counting-out thread works
        // for another request, whose binding is current on it meanwhile
        builder.join();
        REQUIRE(lastNode->isBound());
        {
            egress::BindingScope other{Text{otherId}};
            if (held->inflight.fetch_sub(1) == 1 && held->takeQuarantine()) {
                REQUIRE_NO_ERROR(held->endUnended());
                endpoint->releasePipe(held);
            }
            // Its own binding is current again once the end is done
            REQUIRE(egress::currentBinding() == Text{otherId});
        }
        REQUIRE(count("end:cc_last:begin") == 1);
        REQUIRE(count("binding:" + bindingId) == 1);
        REQUIRE(count("binding:" + otherId) == 0);
        REQUIRE_FALSE(lastNode->isBound());
        REQUIRE_FALSE(held->hasUnended());
        REQUIRE_FALSE(held->busy.load());
    };

    SECTION("a binding still being built when the pass reaches it is ended by the pipe's last call, never left for the next request (third round, item 2), in the request's binding (R396)") {
        deferredEnd("0123456789abcdef0123456789abcdef");
    }

    SECTION("a deferred end of a pipe with no caller runs as engine-level work, never in the binding of the thread that counts out (R396)") {
        deferredEnd("");
    }

    SECTION("a node's endInstance the endpoint's end runs reaches the node's own handle") {
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);
        ServicePipe held = *pipe;
        REQUIRE_NO_ERROR(held->open(entry));
        REQUIRE_NO_ERROR(held->close());

        // The pipe is never put back: the endpoint's end ends its binding,
        // on this thread, after marking the pipe closing and counting it
        // back in (no longer busy). cc_last's endInstance uses its own
        // handle there; before, that call was refused
        setState("own_touch_in_end", "own-touch-at-the-end");
        REQUIRE_NO_ERROR(test.disconnect());
        REQUIRE(count("end:cc_last:begin") == 1);
        REQUIRE(result("own-touch-at-the-end") == "written");
    }

    SECTION("a deferred end's endInstance reaches the node's own handle, though the pipe is marked closing") {
        // The deferred end runs on the thread that counts the last call out,
        // after putPipe() marked the pipe closing; cc_last's endInstance uses
        // its own handle there. Before, that call was refused
        setState("own_touch_in_end", "own-touch-in-a-deferred-end");
        deferredEnd("");
        REQUIRE(result("own-touch-in-a-deferred-end") == "written");
    }

    SECTION("a driver that comes in after a put claimed the binding runs nothing; the thread ending it still does") {
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);
        ServicePipe held = *pipe;
        const uint64_t generation = held->generation.load();
        util::Guard unclaim{[] {}, [&] {
                                held->endingGeneration = 0;
                                held->putGeneration = 0;
                            }};

        // A put has claimed the binding, as Python's putPipe does before it
        // looks at the driving count: a lane that counts itself in after
        // that runs no node (before, it ran, and the put freed the slot
        // under it)
        held->putGeneration = generation;
        REQUIRE_ERROR(held->open(entry), Ec::InvalidCommand,
                      "being put back");
        REQUIRE(held->driving.load() == 0);

        // The pipe's own ending marks admit nothing on their own: they
        // outlive the put that set them, so a thread whose put has returned
        // is refused like any other
        held->endingThread = std::this_thread::get_id();
        held->endingGeneration = generation;
        REQUIRE_ERROR(held->open(entry), Ec::InvalidCommand,
                      "being put back");
        REQUIRE(held->driving.load() == 0);

        // The thread ending the binding, inside its ending scope (putPipe()
        // holds one while it runs), is never refused: a node's endInstance
        // writes on into the next node
        {
            EndingScope ending{held.get(), generation};
            REQUIRE_NO_ERROR(held->open(entry));
            REQUIRE_NO_ERROR(held->close());
        }

        // Unclaimed, the binding is put back as usual
        held->endingGeneration = 0;
        held->putGeneration = 0;
        REQUIRE_NO_ERROR(endpoint->putPipe(held));
    }

    SECTION("a second end of a binding waits for the first one's endInstance (third round, item 6)") {
        auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(pipe);
        ServicePipe held = *pipe;
        REQUIRE_NO_ERROR(held->open(entry));
        REQUIRE_NO_ERROR(held->close());
        call("write_kept", "bind-last", "x");
        call("join");
        auto lastNode = nodeOf(endpoint, held, "cc_last");
        REQUIRE(lastNode->isBound());

        // One thread ends the binding, its endInstance held until the test
        // lets it go; a second end, started meanwhile, does not return while
        // it is held, and returns only once the first is done, so nothing
        // resets the filter under that endInstance
        setState("end_hold", true);
        std::thread first([&] { (void)lastNode->releaseBinding(); });
        util::Guard joinFirst{[] {}, [&] {
                                  releaseEnd();
                                  if (first.joinable()) first.join();
                              }};
        REQUIRE(waitLogged("end:cc_last:begin"));
        Error secondResult;
        std::atomic<bool> secondReturned{false};
        std::atomic<bool> doneWhenSecondReturned{false};
        std::thread second([&] {
            secondResult = lastNode->releaseBinding();
            doneWhenSecondReturned = count("end:cc_last:done") == 1;
            secondReturned = true;
        });
        util::Guard joinSecond{[] {}, [&] {
                                   releaseEnd();
                                   if (second.joinable()) second.join();
                               }};

        // Time for the second end to return early, were it to; then the
        // first is let go
        std::this_thread::sleep_for(std::chrono::milliseconds(200));
        const bool returnedWhileHeld = secondReturned.load();
        releaseEnd();
        second.join();
        first.join();
        REQUIRE_FALSE(returnedWhileHeld);
        REQUIRE_NO_ERROR(secondResult);
        REQUIRE(doneWhenSecondReturned.load());
        REQUIRE(count("end:cc_last:begin") == 1);
        REQUIRE_NO_ERROR(endpoint->putPipe(held));
    }

    REQUIRE_NO_ERROR(test.disconnect());
}

}  // namespace rocketride::store
