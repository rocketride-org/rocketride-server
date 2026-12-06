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

#include <pybind11/embed.h>

#include <set>

#include "../store.h"

//-----------------------------------------------------------------------------
// A monitor that records every `>DBG` line the engine emits. The emission gate
// also requires an app monitor, so this one claims to be one.
//-----------------------------------------------------------------------------
namespace {
class CaptureMonitor : public engine::monitor::TestConsole {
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
    IFilterTest test({"pipe", "null", "bottom"});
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
            engine::python::LockPython lock;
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
            REQUIRE(egress::sentBinding() == Text{id});
        }
        // The scope ended: engine-level work again, which names NoBinding
        REQUIRE(egress::currentBinding().empty());
        REQUIRE(egress::sentBinding() == Text{egress::NoBinding});

        // A frozen Caller's attribute reads the same; no text there is none
        {
            engine::python::LockPython lock;
            auto frozen = pybind11::module_::import("types").attr("SimpleNamespace")(
                pybind11::arg("correlationId") = "fedcba9876543210fedcba9876543210");
            (*pipe)->setCaller(frozen);
        }
        REQUIRE(*(*pipe)->binding() == Text{"fedcba9876543210fedcba9876543210"});
        {
            engine::python::LockPython lock;
            pybind11::dict caller;
            caller["correlationId"] = 7;
            (*pipe)->setCaller(caller);
        }
        REQUIRE(!(*pipe)->binding());

        // putPipe clears it with the caller: the slot's next holder names none
        {
            engine::python::LockPython lock;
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
            engine::monitor::Monitor::FactoryArgs{"TestConsole"});
        ap::Ptr<engine::monitor::Monitor> mine(
            capture, [](engine::monitor::Monitor *p) { delete p; });
        auto saved = _mv(::engine::config::monitor());
        ::engine::config::monitor() = _mv(mine);
        util::Guard restore{[] {}, [&] {
                                ::engine::config::monitor() = _mv(saved);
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
    engine::python::LockPython lock;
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
    engine::python::LockPython lock;
    std::vector<std::string> out;
    for (auto item : py::module_::import("fptest").attr(name))
        out.push_back(py::cast<std::string>(item));
    return out;
}

// The package's record of whether the object had failed at each close hook
std::vector<bool> failedAtClose() {
    // Copied out under the GIL, one flag per close hook, in hook order
    engine::python::LockPython lock;
    std::vector<bool> out;
    for (auto item : py::module_::import("fptest").attr("failed_at_close"))
        out.push_back(py::cast<bool>(item));
    return out;
}

// Names the hook that cancels the request, and whether it then stops the
// flush pass there (preventDefault: no node boundary follows it)
void cancelIn(const char *where, bool prevent = false) {
    // Written under the GIL into the dict every hook reads
    engine::python::LockPython lock;
    auto state = py::module_::import("fptest").attr("state");
    state["cancel_in"] = where;
    state["prevent"] = prevent;
}

// Names the close hooks that raise once they have recorded their close
void raiseIn(const std::vector<std::string> &hooks) {
    // Written under the GIL into the dict every hook reads
    engine::python::LockPython lock;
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
// current on the thread as its binding ends (R396)
class RecordingInstance : public engine::store::filter::python::IFilterInstance {
public:
    using Parent = engine::store::filter::python::IFilterInstance;
    using Parent::Parent;

    Error endBinding() noexcept override {
        endedIn.push_back(egress::currentBinding());
        return Parent::endBinding();
    }
};
}  // namespace flushpass

TEST_CASE("store::flushPass") {
    using namespace flushpass;
    using PyFilterGlobal = engine::store::filter::python::IFilterGlobal;
    using PyFilterInstance = engine::store::filter::python::IFilterInstance;
    using engine::store::pythonBase::IPythonGlobalBase;
    using engine::store::pythonBase::IPythonInstanceBase;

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

    IFilterTest test({"pipe", "bottom"}, taskConfig);
    REQUIRE_NO_ERROR(test.connect());

    // One request: a pipe with its object open, inside the request's binding
    // as its opener sets it (R396; checked once the binding ends, below)
    auto pipe = test.getPipe();
    REQUIRE_NO_ERROR(pipe);
    const std::string binding = "0123456789abcdef0123456789abcdef";
    {
        engine::python::LockPython lock;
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
        // The first node's close raises (R223): the nodes after it still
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

    // putPipe's endInstance pass ran inside the request's binding (R396), as
    // its calls did, never as the explicit none; and only for the pass
    REQUIRE(endedIn == std::vector<Text>{Text{binding}});
    REQUIRE(egress::currentBinding().empty());
    REQUIRE_NO_ERROR(test.disconnect());
}
