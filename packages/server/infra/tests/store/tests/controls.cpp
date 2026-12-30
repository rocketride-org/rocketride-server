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

#include <tuple>

#include "../store.h"

namespace rocketride::store {

namespace py = pybind11;
using namespace rocketride::store::python_base;

//-----------------------------------------------------------------------------
// One node, one IGlobal PER CALLER (plan 4.1 rule 1, C.22): the key is the
// control a binding came through, the caller inside it (org and user) and the
// fingerprint of the configuration its frame carried. So two controls never
// share one however alike their configuration, two callers of one control get
// one each, callers with no user share their control's, and a frame carrying a
// changed configuration gets a slot of its own rather than an older one.
//
// The node under test is a Python package injected into sys.modules and
// registered for the test thread as a custom service with its filter
// factories, so nothing in nodes/ is touched. Its IGlobal records every
// beginGlobal / endGlobal with glb.controlId and the label it read from
// glb.connConfig; its IInstance records the label of the global it was handed
// and the control and user of its caller.
//-----------------------------------------------------------------------------
namespace {

constexpr const char *kNodeType = "ctl_node";
constexpr const char *kNodePackage = "ctltest";

// The label the task file configures the node with: what the default slot
// (a binding without a caller) must read, as distinct from no config at all
constexpr const char *kTaskLabel = "task-cfg";

// The test node. Run again for every section: fresh records each time
constexpr const char *kNodeSource = R"PY(
import importlib.machinery
import sys
import threading
import time
import types

from rocketlib import IGlobalBase, IInstanceBase, IJson, isCancelled

log = []              # ('begin' | 'end' | 'ended', glb.controlId, label), in order
seen = []             # (IGlobal.label, self.caller.controlId, self.caller.userId)
raise_on_end = set()  # labels whose endGlobal raises
state = {'begin_delay': 0.0,  # seconds beginGlobal sleeps: widens the build window
         'stash': False,      # stash glb.connConfig and self.config at MODULE scope
         'begin_raise': False,  # beginGlobal keeps self and then RAISES
         'hold_end': '',      # what keeps endGlobal inside the node (_stay_inside)
         'forge_in': ''}      # the hook whose node code names a caller
kept = {}             # what beginGlobal stashed: outlives the IGlobal
asking = []           # (self._rr_node, self._rr_binding) as beginGlobal saw them
after = []            # the same two once the build has returned
owners = []           # (instance._rr_node, its IGlobal._rr_node) as the ENGINE wrote them
handles = {}          # 'endpoint': the endpoint object, put here by the case
forged = []           # (hook, what came back) for each hook that named a caller
inside = threading.Event()  # an endGlobal is held inside the node
let_go = threading.Event()  # the case lets it go


def _stay_inside():
    # 'gate': until the case lets it go. 'stop': until the thread it runs on
    # is asked to stop. The 60 s only end a broken run
    inside.set()
    if state['hold_end'] == 'gate':
        let_go.wait(60)
    until = time.monotonic() + 60
    while state['hold_end'] == 'stop' and not isCancelled() and time.monotonic() < until:
        time.sleep(0.001)


def _name_a_caller(hook):
    # THE HOOK ITSELF NAMES A CALLER, which is the thing node code may not do.
    # Driven from inside a real hook the engine called, rather than from a
    # forged lifecycle scope, so what this records is whether the engine
    # actually marks the hook it is calling - not whether the mark works
    if state['forge_in'] != hook:
        return
    try:
        handles['endpoint'].getPipe(caller={'controlId': 'control-1',
                                           'orgId': 'org-1',
                                           'userId': 'user-2'})
        forged.append((hook, 'ALLOWED'))
    except Exception as exc:
        forged.append((hook, str(exc)))


class IGlobal(IGlobalBase):
    label = None

    def beginGlobal(self):
        # glb.connConfig is the configuration as an owned dict
        self.label = self.glb.connConfig.get('label')
        if state['begin_delay']:
            time.sleep(state['begin_delay'])
        if state['stash']:
            kept['connConfig'] = self.glb.connConfig
            kept['config'] = self.config
        # Who the engine says is asking, which is what a credential request
        # carries: this node, and the binding whose request is building the
        # slot. Recorded rather than used, so the case can assert both
        asking.append((getattr(self, '_rr_node', None), getattr(self, '_rr_binding', None)))
        if state['begin_raise']:
            # A node that hands itself to something that outlives the build
            # and THEN fails: the engine drops its own reference, this one
            # stays, and what it is left holding is what the case reads
            kept['global'] = self
            raise RuntimeError('beginGlobal failed for ' + str(self.label))
        log.append(('begin', self.glb.controlId, self.label))

    def endGlobal(self):
        log.append(('end', self.glb.controlId, self.label))
        _name_a_caller('endGlobal')
        if state['hold_end']:
            _stay_inside()
            log.append(('ended', self.glb.controlId, self.label))
        if self.label in raise_on_end:
            raise RuntimeError('endGlobal failed for ' + self.label)


class IInstance(IInstanceBase):
    def beginInstance(self):
        seen.append((self.IGlobal.label, self.caller.controlId, self.caller.userId))
        # What the IGlobal is left holding once its build has returned: the
        # node still, the building binding no longer
        after.append((getattr(self.IGlobal, '_rr_node', None),
                      getattr(self.IGlobal, '_rr_binding', None)))
        # And what the engine wrote on the INSTANCE itself, which is what a
        # credential request from an instance has to name. Read off self,
        # never off the IGlobal: the lookup does not reach through
        owners.append((getattr(self, '_rr_node', None),
                       getattr(self.IGlobal, '_rr_node', None)))
        _name_a_caller('beginInstance')


def _module(name, **attrs):
    module = types.ModuleType(name)
    module.__spec__ = importlib.machinery.ModuleSpec(name, None)
    module.__dict__.update(attrs)
    sys.modules[name] = module
    return module


package = _module('ctltest', log=log, seen=seen, raise_on_end=raise_on_end, state=state, kept=kept,
                  asking=asking, after=after, owners=owners, handles=handles, forged=forged,
                  inside=inside, let_go=let_go)
package.__path__ = []
_module('ctltest.IGlobal', IGlobal=IGlobal)
_module('ctltest.IInstance', IInstance=IInstance)
)PY";

// The node's service definition: a python filter whose package is ctltest
json::Value nodeDefinition() {
    json::Value def = R"({
        "register": "filter", "node": "python", "classType": ["text"],
        "capabilities": [], "lanes": {"text": ["text"]},
        "propertyDefinitions": {
            "ctl_node.label": {"type": "string", "title": "Label"}
        },
        "properties": ["ctl_node.label"],
        "icon": "data:image/svg+xml;base64,PHN2Zy8+"
    })"_json;
    def["title"] = kNodeType;
    def["protocol"] = _ts(kNodeType, "://");
    def["path"] = kNodePackage;
    def["prefix"] = kNodeType;

    json::Value list = json::arrayValue;
    list.append(def);
    return list;
}

// Installs the python package
void installNode() {
    rocketride::python::LockPython lock;
    py::exec(kNodeSource);
}

// One record of the node's log or seen list
using Record = std::tuple<std::string, std::string, std::string>;

std::vector<Record> records(const char *name) {
    rocketride::python::LockPython lock;
    std::vector<Record> out;
    for (auto item : py::module_::import(kNodePackage).attr(name)) {
        auto fields = item.cast<py::tuple>();
        auto field = [&](size_t i) {
            return fields[i].is_none() ? std::string()
                                       : py::cast<std::string>(fields[i]);
        };
        out.emplace_back(field(0), field(1), field(2));
    }
    return out;
}

std::vector<Record> entries(const char *kind) {
    std::vector<Record> out;
    for (auto &record : records("log"))
        if (std::get<0>(record) == kind) out.push_back(record);
    return out;
}

// What the engine told the IGlobal while it was built: (node, binding) rows
std::vector<std::pair<std::string, std::string>> askedAs(const char *name) {
    rocketride::python::LockPython lock;
    std::vector<std::pair<std::string, std::string>> rows;
    for (const auto &row : py::module_::import(kNodePackage).attr(name)) {
        const auto pair = py::cast<py::tuple>(row);
        const auto text = [](const py::handle &value) -> std::string {
            return value.is_none() ? std::string()
                                   : py::cast<std::string>(py::str(value));
        };
        rows.emplace_back(text(pair[0]), text(pair[1]));
    }
    return rows;
}

void setBeginDelay(double seconds) {
    rocketride::python::LockPython lock;
    py::module_::import(kNodePackage).attr("state")["begin_delay"] = seconds;
}

void setStash(bool stash) {
    rocketride::python::LockPython lock;
    py::module_::import(kNodePackage).attr("state")["stash"] = stash;
}

// beginGlobal keeps self and then raises: a build that fails after handing
// the object to something that outlives it
void setBeginRaise(bool raising) {
    rocketride::python::LockPython lock;
    py::module_::import(kNodePackage).attr("state")["begin_raise"] = raising;
}

void raiseOnEnd(const char *label) {
    rocketride::python::LockPython lock;
    py::module_::import(kNodePackage).attr("raise_on_end").attr("add")(label);
}

// Keeps every endGlobal inside the node from here on: 'gate' until letEndGo,
// 'stop' until the thread that runs it is asked to stop
void holdEnd(const char *until) {
    rocketride::python::LockPython lock;
    py::module_::import(kNodePackage).attr("state")["hold_end"] = until;
}

// Waits until an endGlobal is held; false when none came
bool insideEnd() {
    rocketride::python::LockPython lock;
    return py::cast<bool>(
        py::module_::import(kNodePackage).attr("inside").attr("wait")(60));
}

void letEndGo() {
    rocketride::python::LockPython lock;
    py::module_::import(kNodePackage).attr("let_go").attr("set")();
}

// ARM A REAL HOOK TO NAME A CALLER: the named hook's node code calls
// getPipe(caller=...) the next time the engine calls it, and records what came
// back. The endpoint handle is put where the hook can reach it, because a node
// is given no endpoint of its own - where the hook got the handle is not what
// the case is about, and a node that holds one is the case the refusal exists
// for
template <typename Endpoint>
void forgeCallerIn(const char *hook, Endpoint &endpoint) {
    rocketride::python::LockPython lock;
    auto package = py::module_::import(kNodePackage);
    package.attr("state")["forge_in"] = hook;
    package.attr("handles")["endpoint"] =
        py::cast(endpoint.get(), py::return_value_policy::reference);
}

void forgeNowhere() {
    rocketride::python::LockPython lock;
    auto package = py::module_::import(kNodePackage);
    package.attr("state")["forge_in"] = "";
    package.attr("handles").attr("clear")();
    package.attr("forged").attr("clear")();
}

// A binding under test: the pipe and the entry it has open
struct Binding {
    ServicePipe pipe;
    Entry entry;
};

// The node's position in the endpoint stack - the index the open's config
// list is addressed by
size_t nodeIndex(ServiceEndpoint &endpoint) {
    for (size_t i = 0; i < endpoint->pipeStack.size(); ++i)
        if (endpoint->pipeStack[i].id == kNodeType) return i;
    FAIL("the node is not on the stack");
    return 0;
}

// Who a binding comes from, as the server stamps it: the control it came
// through and the caller inside it. All empty and no config: no caller at
// all (the default slot)
struct Stamp {
    std::string controlId;
    std::string orgId;
    std::string userId;
};

// One caller of one control, named for the user: the common shape of a
// stamp in these cases. The configuration's fingerprint is part of the key
// too, and openStamped fills it from the config the frame carries, so a case
// that changes only the configuration gets a different slot without saying so
Stamp caller(const std::string &controlId, const std::string &userId) {
    return {controlId, userId.empty() ? std::string() : "org-1", userId};
}

// One caller, with its org named: for the cases that separate callers by ORG
// alone, where `caller` would move the user at the same time
Stamp callerIn(const std::string &controlId, const std::string &orgId,
               const std::string &userId) {
    return {controlId, orgId, userId};
}

// Takes a pipe, stamps the caller the server would (none when the stamp is
// empty and no config is given) and opens an entry: the first touch of the
// node under that key. A null config is an open without one; otherwise it
// is this node's entry of the open's config list, as stored
Error openStamped(test::IFilterTest &test, ServiceEndpoint &endpoint,
                  Binding &binding, const Stamp &stamp,
                  const json::Value *nodeConfig, const char *name) {
    auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
    if (!pipe) return pipe.ccode();
    binding.pipe = *pipe;

    if (!stamp.controlId.empty() || !stamp.userId.empty() || nodeConfig) {
        rocketride::python::LockPython lock;
        py::dict caller;
        caller["controlId"] = stamp.controlId;
        if (!stamp.orgId.empty()) caller["orgId"] = stamp.orgId;
        if (!stamp.userId.empty()) caller["userId"] = stamp.userId;

        // The FINGERPRINT of the configuration, as the server stamps one:
        // the fourth part of the slot key, so a frame carrying a different
        // configuration gets a slot of its own. The server hashes the whole
        // resolved configuration; the text of this node's entry is enough
        // here, and it reads better in a failure message than a hash would
        // EVERY frame of a control carries one, not only the ones that
        // carry configuration: a write, a close or an attached tool call is
        // stamped with it too, so a frame with a control and no fingerprint
        // is not a shape the server produces
        if (!stamp.controlId.empty())
            caller["globalKey"] = nodeConfig
                                      ? std::string(nodeConfig->stringify())
                                      : std::string("fp-without-config");

        // A real frame always carries a correlationId: the engine reads the
        // binding from it, and the binding is what a credential request
        // names as the one building a slot. Without it here the engine has
        // no binding and a case about which binding is building would prove
        // nothing
        if (!stamp.userId.empty())
            caller["correlationId"] = "cid-" + stamp.userId;
        if (nodeConfig) {
            py::list config;
            for (size_t i = 0; i < endpoint->pipeStack.size(); ++i)
                config.append(py::dict());
            config[nodeIndex(endpoint)] =
                rocketride::python::pyjson::jsonToDict(*nodeConfig);
            caller["config"] = config;
        }
        // Through setCaller, as getPipe does it: that is where the engine
        // CAPTURES the key fields (control, org, user, fingerprint), so a
        // harness that assigned pipe->caller directly would leave the key
        // empty and every binding would land on the default slot
        binding.pipe->setCaller(caller);
    }

    binding.entry = test.getDummyEntry(name);
    return binding.pipe->open(binding.entry);
}

// A config holding one plain label; a null label is no config
json::Value labelConfig(const char *label) {
    json::Value mine = json::objectValue;
    mine["label"] = label;
    return mine;
}

// The common case: one caller of one control, whose open carries one plain
// label. A null label is an open without config
Error openUnder(test::IFilterTest &test, ServiceEndpoint &endpoint, Binding &binding,
                const Stamp &stamp, const char *label,
                const char *name = "object.txt") {
    if (!label) return openStamped(test, endpoint, binding, stamp, nullptr, name);

    auto mine = labelConfig(label);
    return openStamped(test, endpoint, binding, stamp, &mine, name);
}

// A node config whose label is listed as a sealed secret. The engine no
// longer opens one, so what this is FOR is the refusals: `plain` says whether
// the value is also there in the open, which is the difference between a
// config that can run and one that cannot
json::Value sealedLabel(const char *label, bool plain) {
    json::Value config = json::objectValue;
    if (plain) config["label"] = label;
    config["secureParameters"]["secure"].append("label");
    config["secureParameters"]["token"] = "an-opaque-stored-token";
    return config;
}

// Closes the entry and returns the pipe: the binding ends
Error closeUnder(ServiceEndpoint &endpoint, Binding &binding) {
    auto closed = binding.pipe->close();
    auto put = endpoint->putPipe(binding.pipe);
    return closed || put;
}

// The node's global on the endpoint: the pipe head's next filter
std::shared_ptr<IPythonGlobalBase> nodeGlobal(ServicePipe &pipe) {
    return std::dynamic_pointer_cast<IPythonGlobalBase>(pipe->pDown->global);
}

// A sweep that treats everything not held as idle
void sweepNow() {
    async::sleep(5ms);
    IPythonGlobalBase::sweepIdleGlobals(std::chrono::seconds(0));
}

// Shortens the sweep thread's period for the life of the scope: a case about
// the thread itself cannot wait a minute for it
class SweepPeriodScope {
public:
    explicit SweepPeriodScope(std::chrono::milliseconds period) noexcept
        : m_saved(g_sweepPeriod.exchange(period)) {}
    ~SweepPeriodScope() { g_sweepPeriod = m_saved; }

private:
    std::chrono::milliseconds m_saved;
};

// Makes every slot of the node look idle for longer than the sweep thread
// allows, without the wait
void backdate(const std::shared_ptr<IPythonGlobalBase> &global) {
    for (auto &key : global->globalKeys()) {
        rocketride::python::LockPython lock;
        auto slot = global->acquireSlot(key, py::none());
        REQUIRE_NO_ERROR(slot);
        auto held = *slot;
        global->releaseSlot(*slot);
        held->lastTouch = IPythonGlobalBase::Clock::now() -
                          2 * std::chrono::seconds(CONST_IGLOBAL_IDLE_SECONDS);
    }
}

// The server's release of a CONTROL, as the data channel's `release`
// delivers it: every caller's slot of that control
void releaseNow(const char *controlId) {
    IPythonGlobalBase::releaseGlobals(controlId);
}

/// A release that names ONE configuration, as the server's does after a
/// configuration change
void releaseNow(const char *controlId, const Text &globalKey) {
    IPythonGlobalBase::releaseGlobals(controlId, globalKey);
}

// Lowers the live caller-slot cap for the life of the scope. Reaching the
// real cap would mean building 256 Python IGlobals; the behaviour is what
// the case is about, not the scale
class CallerSlotCapScope {
public:
    explicit CallerSlotCapScope(size_t cap) noexcept
        : m_saved(rocketride::store::python_base::g_maxCallerSlots) {
        rocketride::store::python_base::g_maxCallerSlots = cap;
    }
    ~CallerSlotCapScope() {
        rocketride::store::python_base::g_maxCallerSlots = m_saved;
    }

private:
    size_t m_saved;
};

// A monitor that records every `>GLB` line the engine writes: what the server
// is told about a slot. The engine writes the line to an app monitor only, so
// this one claims to be one
class SlotLineMonitor : public rocketride::monitor::TestConsole {
public:
    using TestConsole::TestConsole;

    std::vector<std::string> lines;

    void other(TextView key, TextView param) noexcept override {
        if (key == "GLB"_tv)
            lines.push_back(std::string(param.data(), param.length()));
    }

    bool isAppMonitor() noexcept override { return true; }
};

// Whether a `>GLB` line carries this quoted value, whatever spacing the
// writer gives the line
bool says(const std::string &line, const std::string &value) {
    return line.find("\"" + value + "\"") != std::string::npos;
}

// The incarnation a `>GLB` line names, whatever spacing the writer gives the
// line; zero when it names none
uint64_t incarnationOf(const std::string &line) {
    const std::string name = "\"incarnation\"";
    auto at = line.find(name);
    if (at == std::string::npos) return 0;
    at += name.size();
    while (at < line.size() && (line[at] == ':' || line[at] == ' ')) ++at;

    uint64_t value = 0;
    while (at < line.size() && line[at] >= '0' && line[at] <= '9')
        value = value * 10 + static_cast<uint64_t>(line[at++] - '0');
    return value;
}

}  // namespace

TEST_CASE("store::controls") {
    // The node: its package, its definition for this thread, its factories
    installNode();
    auto scope = IServices::withCustomServices(nodeDefinition());
    REQUIRE_NO_ERROR(scope);

    auto factoryGlobal =
        Factory::makeFactory<rocketride::store::filter::python::IFilterGlobal,
                             IPythonGlobalBase>("ctl_node"_itv);
    auto factoryInstance =
        Factory::makeFactory<rocketride::store::filter::python::IFilterInstance,
                             IPythonInstanceBase>("ctl_node"_itv);
    REQUIRE_NO_ERROR(Factory::registerFactory(factoryGlobal, factoryInstance));
    util::Guard deregister{[] {}, [&] {
                               Factory::deregisterFactory(factoryGlobal,
                                                          factoryInstance);
                           }};

    // The node rides the task file with a configuration of its own: the
    // default slot runs on it, a caller's slot on the config its frame carries
    json::Value node = json::objectValue;
    node["id"] = kNodeType;
    node["provider"] = kNodeType;
    node["config"]["label"] = kTaskLabel;
    json::Value taskConfig = json::objectValue;
    taskConfig["config"]["service"]["filters"].append(node);

    test::IFilterTest test({"pipe", "bottom"}, taskConfig);
    REQUIRE_NO_ERROR(test.connect());

    // Nothing per caller is built with the endpoint
    REQUIRE(entries("begin").empty());

    // Reach the endpoint and the node's global
    auto first = test.getPipe();
    REQUIRE_NO_ERROR(first);
    auto endpoint = (*first)->endpoint;
    auto global = nodeGlobal(*first);
    REQUIRE(global);
    REQUIRE_NO_ERROR(test.putPipe(*first));
    REQUIRE(entries("begin").empty());

    SECTION("two callers on one node: two IGlobals, each begun with its own config") {
        Binding a, b;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a, caller("control-a", "user-a"), "a-cfg", "a.txt"));
        REQUIRE_NO_ERROR(openUnder(test, endpoint, b, caller("control-b", "user-b"), "b-cfg", "b.txt"));

        // Each IGlobal NAMES ITS CONTROL again: a slot belongs to one
        // caller of one control, so it names the control it serves
        auto begins = entries("begin");
        REQUIRE(begins.size() == 2);
        REQUIRE(begins[0] == Record{"begin", "control-a", "a-cfg"});
        REQUIRE(begins[1] == Record{"begin", "control-b", "b-cfg"});

        // Each binding's instance sees the global of its own caller
        auto seen = records("seen");
        REQUIRE(seen.size() == 2);
        REQUIRE(seen[0] == Record{"a-cfg", "control-a", "user-a"});
        REQUIRE(seen[1] == Record{"b-cfg", "control-b", "user-b"});

        auto keys = global->globalKeys();
        REQUIRE(keys.size() == 2);

        REQUIRE_NO_ERROR(closeUnder(endpoint, a));
        REQUIRE_NO_ERROR(closeUnder(endpoint, b));

        // Ending the binding does not end the caller's global
        REQUIRE(entries("end").empty());
        REQUIRE(global->globalKeys().size() == 2);
    }

    SECTION("the same caller twice: one IGlobal, begun once") {
        Binding a1, a2;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a1, caller("control-a", "user-a"), "a-cfg", "a1.txt"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, a1));
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a2, caller("control-a", "user-a"), "a-cfg", "a2.txt"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, a2));

        REQUIRE(entries("begin").size() == 1);
        auto seen = records("seen");
        REQUIRE(seen.size() == 2);
        REQUIRE(std::get<2>(seen[0]) == "user-a");
        REQUIRE(std::get<2>(seen[1]) == "user-a");
        REQUIRE(global->globalKeys().size() == 1);
    }

    SECTION("two controls NEVER share an IGlobal, even on the same configuration") {
        // The rule that changed. The same resolved configuration used to
        // mean one shared IGlobal; now an IGlobal belongs to one caller of
        // one control, so two controls get one each however alike they are -
        // which is what lets a node keep that caller's connections, clients
        // and credentials on it
        auto config = labelConfig("shared-cfg");
        Binding one, two;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, one,
                                     caller("control-1", "user-1"), &config,
                                     "one.txt"));
        REQUIRE_NO_ERROR(openStamped(test, endpoint, two,
                                     caller("control-2", "user-2"), &config,
                                     "two.txt"));

        // TWO beginGlobals, each naming its own control
        auto begins = entries("begin");
        REQUIRE(begins.size() == 2);
        REQUIRE(begins[0] == Record{"begin", "control-1", "shared-cfg"});
        REQUIRE(begins[1] == Record{"begin", "control-2", "shared-cfg"});

        auto seen = records("seen");
        REQUIRE(seen.size() == 2);
        REQUIRE(seen[0] == Record{"shared-cfg", "control-1", "user-1"});
        REQUIRE(seen[1] == Record{"shared-cfg", "control-2", "user-2"});
        REQUIRE(global->globalKeys().size() == 2);

        REQUIRE_NO_ERROR(closeUnder(endpoint, one));
        REQUIRE_NO_ERROR(closeUnder(endpoint, two));
        REQUIRE(entries("end").empty());
    }

    SECTION("two callers of ONE control get one IGlobal each, each naming the control") {
        auto config = labelConfig("one-cfg");
        Binding mine, yours;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, mine,
                                     caller("control-1", "user-1"), &config,
                                     "mine.txt"));
        REQUIRE_NO_ERROR(openStamped(test, endpoint, yours,
                                     caller("control-1", "user-2"), &config,
                                     "yours.txt"));

        // To a caller the node looks like their own engine
        REQUIRE(entries("begin").size() == 2);
        REQUIRE(global->globalKeys().size() == 2);

        auto seen = records("seen");
        REQUIRE(seen.size() == 2);
        REQUIRE(seen[0] == Record{"one-cfg", "control-1", "user-1"});
        REQUIRE(seen[1] == Record{"one-cfg", "control-1", "user-2"});

        REQUIRE_NO_ERROR(closeUnder(endpoint, mine));
        REQUIRE_NO_ERROR(closeUnder(endpoint, yours));
    }

    SECTION("anonymous callers of one control share its slot") {
        // No user: the slot is the CONTROL's, and what it holds is the
        // control's own rather than one person's
        auto config = labelConfig("anon-cfg");
        Binding first, second;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, first,
                                     caller("control-1", ""), &config,
                                     "first.txt"));
        REQUIRE_NO_ERROR(openStamped(test, endpoint, second,
                                     caller("control-1", ""), &config,
                                     "second.txt"));

        REQUIRE(entries("begin").size() == 1);
        REQUIRE(global->globalKeys().size() == 1);

        // And a NAMED caller of the same control does not join them
        Binding named;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, named,
                                     caller("control-1", "user-1"), &config,
                                     "named.txt"));
        REQUIRE(entries("begin").size() == 2);
        REQUIRE(global->globalKeys().size() == 2);

        REQUIRE_NO_ERROR(closeUnder(endpoint, first));
        REQUIRE_NO_ERROR(closeUnder(endpoint, second));
        REQUIRE_NO_ERROR(closeUnder(endpoint, named));
    }

    SECTION("a pooled pipe taken again with no caller binds the default slot") {
        // The leak this closes: the caller context and the KEY that says
        // which IGlobal its nodes run on must go together. A pipe whose
        // caller was cleared while its key stayed would bind the PREVIOUS
        // caller's IGlobal - and C++-driven work, a sub-pipe of a
        // caller-less parent and a frame with no caller all take pooled
        // pipes with no caller of their own
        auto config = labelConfig("pooled-cfg");
        Binding stamped;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, stamped,
                                     caller("control-1", "user-1"), &config,
                                     "stamped.txt"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, stamped));

        auto begins = entries("begin");
        REQUIRE(begins.size() == 1);
        REQUIRE(begins[0] == Record{"begin", "control-1", "pooled-cfg"});

        // The same slot, taken again for work with NO caller: the task
        // file's own configuration, and the default slot
        Binding plain;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, plain, Stamp{}, nullptr,
                                   "plain.txt"));

        begins = entries("begin");
        REQUIRE(begins.size() == 2);
        REQUIRE(begins[1] == Record{"begin", "", kTaskLabel});

        // And the node saw no caller at all, rather than the last one
        auto seen = records("seen");
        REQUIRE(seen.size() == 2);
        REQUIRE(std::get<1>(seen[1]).empty());
        REQUIRE(std::get<2>(seen[1]).empty());
        REQUIRE_NO_ERROR(closeUnder(endpoint, plain));
    }

    SECTION("node code may not name a caller, because that would choose an IGlobal") {
        // caller= is reachable from any holder of an endpoint handle, node
        // code included - and now that a slot is keyed by the caller,
        // naming another user of the control would bind THAT user's IGlobal
        // and whatever it holds. A thread inside a pipe's chain is running
        // node code; the engine's own openers never are
        auto config = labelConfig("guard-cfg");
        Binding mine;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, mine,
                                     caller("control-1", "user-1"), &config,
                                     "mine.txt"));

        std::string raised;
        _block() {
            // Inside the pipe's chain, as node code is while it runs
            InChain inChain{mine.pipe, InChain::Kind::Call};
            rocketride::python::LockPython lock;
            py::object ep = py::cast(endpoint.get(),
                                     py::return_value_policy::reference);
            py::dict forged;
            forged["controlId"] = "control-1";
            forged["orgId"] = "org-1";
            forged["userId"] = "user-2";
            forged["globalKey"] = std::string(config.stringify());
            try {
                ep.attr("getPipe")(py::arg("caller") = forged);
            } catch (py::error_already_set &e) {
                raised = py::cast<std::string>(py::str(e.value()));
            }
        }

        REQUIRE_FALSE(raised.empty());
        REQUIRE(raised.find("the server's to set") != std::string::npos);

        // And no second IGlobal was built for the caller it named
        REQUIRE(entries("begin").size() == 1);
        REQUIRE(global->globalKeys().size() == 1);
        REQUIRE_NO_ERROR(closeUnder(endpoint, mine));
    }

    SECTION("node code may not name a caller inside a lifecycle callback either") {
        // The refusal above fires on the chain mark, which a lane and a call
        // through a node's handle both set. A lifecycle callback has
        // neither: the engine calls the hook directly, so node code in
        // endInstance and its kin could name a caller the refusal exists to
        // refuse. The lifecycle mark is what it fires on there
        auto config = labelConfig("hook-cfg");
        Binding mine;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, mine,
                                     caller("control-1", "user-1"), &config,
                                     "mine.txt"));

        std::string raised;
        _block() {
            // No InChain here, exactly as inside a hook the engine called
            rocketride::store::python_base::LifecycleScope lifecycle;
            rocketride::python::LockPython lock;
            py::object ep = py::cast(endpoint.get(),
                                     py::return_value_policy::reference);
            py::dict forged;
            forged["controlId"] = "control-1";
            forged["orgId"] = "org-1";
            forged["userId"] = "user-2";
            forged["globalKey"] = std::string(config.stringify());
            try {
                ep.attr("getPipe")(py::arg("caller") = forged);
            } catch (py::error_already_set &e) {
                raised = py::cast<std::string>(py::str(e.value()));
            }
        }

        REQUIRE_FALSE(raised.empty());
        REQUIRE(raised.find("the server's to set") != std::string::npos);
        REQUIRE(entries("begin").size() == 1);
        REQUIRE(global->globalKeys().size() == 1);
        REQUIRE_NO_ERROR(closeUnder(endpoint, mine));
    }

    SECTION("a REAL node hook that names a caller is refused, global and instance") {
        // The two sections above drive the refusal from C++, with the mark
        // put there by the case. This one proves the engine marks the hooks
        // it actually calls: the node's own code inside the hook names a
        // caller, and what it is told is read back out of the node.
        //
        // One global hook and one instance hook, because the engine calls
        // them from different places: endGlobal runs while the slot is torn
        // down, beginInstance while a binding's instance is built
        const char *hook = nullptr;
        SECTION("endGlobal") { hook = "endGlobal"; }
        SECTION("beginInstance") { hook = "beginInstance"; }

        Binding mine;
        forgeCallerIn(hook, endpoint);

        REQUIRE_NO_ERROR(openUnder(test, endpoint, mine,
                                   caller("control-a", "user-a"), "a-cfg"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, mine));
        // The sweep is what tears the slot down, and so what runs endGlobal:
        // the close only returns the binding
        sweepNow();

        auto attempts = askedAs("forged");
        REQUIRE(attempts.size() == 1);
        REQUIRE(attempts[0].first == hook);
        REQUIRE(attempts[0].second.find("the server's to set")
                != std::string::npos);

        // And the caller it named got no IGlobal of its own out of it
        REQUIRE(entries("begin").size() == 1);
        forgeNowhere();
    }

    SECTION("the lifecycle mark nests, and clears when the outermost ends") {
        using rocketride::store::python_base::LifecycleScope;
        REQUIRE_FALSE(LifecycleScope::inside());
        _block() {
            LifecycleScope outer;
            REQUIRE(LifecycleScope::inside());
            _block() {
                // A hook can reach another: an endInstance that ends a
                // sub-pipe, whose own endInstance then runs
                LifecycleScope inner;
                REQUIRE(LifecycleScope::inside());
            }
            // The inner one leaving must not clear the outer's mark, which
            // is why it counts rather than flags
            REQUIRE(LifecycleScope::inside());
        }
        REQUIRE_FALSE(LifecycleScope::inside());
    }

    SECTION("a sub-pipe runs on its parent's caller, and on its parent's key") {
        // A sub-pipe inherits its parent's binding, so it must inherit the
        // IGlobal with it - and from the key the ENGINE captured for the
        // parent, not from the parent's caller dict, which node code holds
        auto config = labelConfig("parent-cfg");
        Binding parent;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, parent,
                                     caller("control-1", "user-1"), &config,
                                     "parent.txt"));
        REQUIRE(entries("begin").size() == 1);

        // Give the parent a BINDING, the way the server does - through
        // setCaller, so the engine captures it. This harness stamps no
        // correlationId, and without one the case below would compare two
        // empty bindings and pass whatever the code did
        _block() {
            rocketride::python::LockPython lock;
            py::dict stamped =
                py::reinterpret_borrow<py::dict>(parent.pipe->caller());
            stamped["correlationId"] = "cid-parent";
            parent.pipe->setCaller(stamped);
        }
        {
            const auto held = parent.pipe->binding();
            REQUIRE(held);
            REQUIRE(*held == "cid-parent");
        }

        // The node changes its own caller dict, as node code can, and then
        // opens a sub-pipe: the sub-pipe must not follow the change. The
        // correlationId is forged too, because that one decides which
        // request the child's egress is ATTRIBUTED to - which is billing
        _block() {
            rocketride::python::LockPython lock;
            py::dict caller =
                py::reinterpret_borrow<py::dict>(parent.pipe->caller());
            caller["userId"] = "user-forged";
            caller["controlId"] = "control-forged";
            caller["correlationId"] = "cid-forged";
        }

        auto sub = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
        REQUIRE_NO_ERROR(sub);
        Binding child;
        child.pipe = *sub;
        _block() {
            rocketride::python::LockPython lock;
            const auto held = parent.pipe->binding();
            child.pipe->adoptCaller(parent.pipe->caller(),
                                    parent.pipe->callerKey(),
                                    held ? *held : Text{});
        }
        child.entry = test.getDummyEntry("child.txt");
        REQUIRE_NO_ERROR(child.pipe->open(child.entry));

        // The child's egress is attributed to its PARENT's request, and the
        // binding came from the parent's own rather than from the caller
        // dict node code holds
        {
            const auto parentHeld = parent.pipe->binding();
            const auto childHeld = child.pipe->binding();
            REQUIRE(parentHeld);
            REQUIRE(childHeld);
            // The PARENT's binding, not the one the node forged into the
            // dict a moment ago: that is the difference between a
            // sub-pipe's egress being billed to the request that opened it
            // and to one its own node named
            REQUIRE(*childHeld == *parentHeld);
            REQUIRE(*childHeld == "cid-parent");
        }

        // One IGlobal still: the sub-pipe joined its parent's
        REQUIRE(entries("begin").size() == 1);
        REQUIRE(global->globalKeys().size() == 1);
        auto keys = global->globalKeys();
        REQUIRE(keys[0].controlId == "control-1");
        REQUIRE(keys[0].userId == "user-1");

        REQUIRE_NO_ERROR(closeUnder(endpoint, child));
        REQUIRE_NO_ERROR(closeUnder(endpoint, parent));
    }

    SECTION("a release covers every fingerprint of the control") {
        // A control that changed configuration has slots under two
        // fingerprints; the release names the control, so the range walk
        // must take both
        auto first = labelConfig("rel-first");
        auto second = labelConfig("rel-second");
        Binding a, b;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, a,
                                     caller("control-1", "user-1"), &first,
                                     "a.txt"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, a));
        REQUIRE_NO_ERROR(openStamped(test, endpoint, b,
                                     caller("control-1", "user-1"), &second,
                                     "b.txt"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, b));
        REQUIRE(global->globalKeys().size() == 2);

        releaseNow("control-1");

        REQUIRE(entries("end").size() == 2);
        REQUIRE(global->globalKeys().empty());
    }

    SECTION("a release naming ONE configuration leaves the other's slot") {
        // The server names the fingerprint it is retiring after a
        // configuration change, and only that configuration's slots go: the
        // caller whose configuration did not change keeps its IGlobal
        // instead of rebuilding it, which every fingerprint going at once
        // used to cost
        auto first = labelConfig("one-first");
        auto second = labelConfig("one-second");
        Binding a, b;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, a,
                                     caller("control-1", "user-1"), &first,
                                     "a.txt"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, a));
        REQUIRE_NO_ERROR(openStamped(test, endpoint, b,
                                     caller("control-1", "user-2"), &second,
                                     "b.txt"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, b));

        auto keys = global->globalKeys();
        REQUIRE(keys.size() == 2);

        // The one belonging to the first caller, by its user: the
        // fingerprint is the server's and the test does not spell it
        const auto wanted = [&keys](TextView user) -> Text {
            for (const auto &key : keys)
                if (key.userId == user) return key.fingerprint;
            return {};
        };
        const Text going = wanted("user-1");
        const Text staying = wanted("user-2");
        REQUIRE(!going.empty());
        REQUIRE(!staying.empty());
        REQUIRE(going != staying);

        releaseNow("control-1", going);

        // One ended, one left, and the one left is the other caller's
        REQUIRE(entries("end").size() == 1);
        auto after = global->globalKeys();
        REQUIRE(after.size() == 1);
        REQUIRE(after.front().fingerprint == staying);
    }

    SECTION("a claim after a release does not join the slot still held") {
        // A release can only MARK a slot a binding holds: it is retired by
        // whichever binding lets go last. While the mark was on, the slot
        // was still the map's entry for its key, so the next claim JOINED
        // it and ran on the configuration the release was announcing the
        // end of. The claim must get a fresh slot instead
        auto config = labelConfig("held-at-release");
        Binding held;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, held,
                                     caller("control-1", "user-1"), &config,
                                     "a.txt"));
        REQUIRE(entries("begin").size() == 1);

        // Marked, not ended: a binding still holds it
        releaseNow("control-1");
        REQUIRE(entries("end").empty());

        // The same caller and the same configuration: the key is the same,
        // so a bare skip of the released slot would find it again for ever.
        // This is also the case that hangs on that version rather than
        // failing, which is why it is the one to watch in a red run
        Binding fresh;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, fresh,
                                     caller("control-1", "user-1"), &config,
                                     "b.txt"));

        // A SECOND IGlobal was begun: the claim built its own
        REQUIRE(entries("begin").size() == 2);

        // Letting the first go ends the released one, and only it
        REQUIRE_NO_ERROR(closeUnder(endpoint, held));
        REQUIRE(entries("end").size() == 1);

        // The fresh one is still there, and ends when its own holder goes
        REQUIRE(global->globalKeys().size() == 1);
        REQUIRE_NO_ERROR(closeUnder(endpoint, fresh));
    }

    SECTION("two holders of a released slot both end cleanly after a third claim got a fresh one") {
        // The released slot is no longer the map's entry, but it is still
        // alive for every binding holding it: each lets go in its own time
        // and the LAST one ends it, exactly once
        auto config = labelConfig("two-holders");
        Binding one, two;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, one,
                                     caller("control-1", "user-1"), &config,
                                     "a.txt"));
        REQUIRE_NO_ERROR(openStamped(test, endpoint, two,
                                     caller("control-1", "user-1"), &config,
                                     "b.txt"));
        REQUIRE(entries("begin").size() == 1);  // one slot, two holders

        releaseNow("control-1");
        REQUIRE(entries("end").empty());

        Binding third;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, third,
                                     caller("control-1", "user-1"), &config,
                                     "c.txt"));
        REQUIRE(entries("begin").size() == 2);

        // The first holder leaving ends nothing: the other still holds it
        REQUIRE_NO_ERROR(closeUnder(endpoint, one));
        REQUIRE(entries("end").empty());

        // The last holder leaving ends it, once
        REQUIRE_NO_ERROR(closeUnder(endpoint, two));
        REQUIRE(entries("end").size() == 1);

        REQUIRE_NO_ERROR(closeUnder(endpoint, third));
    }

    SECTION("a release naming a configuration no slot was built from ends nothing") {
        auto config = labelConfig("none-of-it");
        Binding a;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, a,
                                     caller("control-1", "user-1"), &config,
                                     "a.txt"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, a));
        REQUIRE(global->globalKeys().size() == 1);

        releaseNow("control-1", "a-key-no-slot-has");

        REQUIRE(entries("end").empty());
        REQUIRE(global->globalKeys().size() == 1);
    }

    SECTION("a release ends EVERY caller's slot of its control, and no other control's") {
        auto config = labelConfig("rel-cfg");
        Binding mine, yours, other;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, mine,
                                     caller("control-1", "user-1"), &config,
                                     "mine.txt"));
        REQUIRE_NO_ERROR(openStamped(test, endpoint, yours,
                                     caller("control-1", "user-2"), &config,
                                     "yours.txt"));
        REQUIRE_NO_ERROR(openStamped(test, endpoint, other,
                                     caller("control-2", "user-1"), &config,
                                     "other.txt"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, mine));
        REQUIRE_NO_ERROR(closeUnder(endpoint, yours));
        REQUIRE_NO_ERROR(closeUnder(endpoint, other));
        REQUIRE(global->globalKeys().size() == 3);

        // One release, both of that control's callers ended, in one step
        releaseNow("control-1");
        REQUIRE(entries("end").size() == 2);
        REQUIRE(global->globalKeys().size() == 1);

        // The other control's is untouched
        auto keys = global->globalKeys();
        REQUIRE(keys.size() == 1);
        REQUIRE(keys[0].controlId == "control-2");
    }

    SECTION("two callers of one control and one user but different orgs do not share") {
        // The org is in the key in its own right. Every other case moves the
        // user and the org together, so this one moves ONLY the org: the same
        // user id in two orgs is two callers, and one must not be served the
        // other's IGlobal
        auto config = labelConfig("org-cfg");
        Binding here, there;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, here,
                                     callerIn("control-1", "org-1", "user-1"),
                                     &config, "here.txt"));
        REQUIRE_NO_ERROR(openStamped(test, endpoint, there,
                                     callerIn("control-1", "org-2", "user-1"),
                                     &config, "there.txt"));

        REQUIRE(entries("begin").size() == 2);
        REQUIRE(global->globalKeys().size() == 2);
        REQUIRE_NO_ERROR(closeUnder(endpoint, here));
        REQUIRE_NO_ERROR(closeUnder(endpoint, there));
    }

    SECTION("an anonymous caller and a named caller of one org do not share") {
        // The same distinction with ONLY the user moving: the anonymous slot
        // is the control's, and a named caller of the same control and org
        // gets their own
        auto config = labelConfig("user-cfg");
        Binding anonymous, named;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, anonymous,
                                     callerIn("control-1", "org-1", ""),
                                     &config, "anon.txt"));
        REQUIRE_NO_ERROR(openStamped(test, endpoint, named,
                                     callerIn("control-1", "org-1", "user-1"),
                                     &config, "named.txt"));

        REQUIRE(entries("begin").size() == 2);
        REQUIRE(global->globalKeys().size() == 2);
        REQUIRE_NO_ERROR(closeUnder(endpoint, anonymous));
        REQUIRE_NO_ERROR(closeUnder(endpoint, named));
    }

    SECTION("a caller whose slot is still HELD does not serve a changed configuration") {
        // The hole the fingerprint closes, and the reason it is in the key.
        // A release can only MARK a slot a binding holds, so without the
        // fingerprint this caller's next request would join the OLD IGlobal
        // - for ever, for a slot that is never idle (the shared anonymous
        // slot under steady traffic)
        auto first = labelConfig("first-cfg");
        Binding working;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, working,
                                     caller("control-1", "user-1"), &first,
                                     "working.txt"));

        // The configuration changes and the server releases the control: the
        // held slot is only marked
        releaseNow("control-1");
        REQUIRE(entries("end").empty());

        // The same caller's next request, carrying the NEW configuration,
        // while the first is still open
        auto second = labelConfig("second-cfg");
        Binding fresh;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, fresh,
                                     caller("control-1", "user-1"), &second,
                                     "fresh.txt"));

        // It got an IGlobal built from ITS OWN configuration
        auto begins = entries("begin");
        REQUIRE(begins.size() == 2);
        REQUIRE(begins[1] == Record{"begin", "control-1", "second-cfg"});

        // And the old one ends when its own request does, not under it
        REQUIRE(entries("end").empty());
        REQUIRE_NO_ERROR(closeUnder(endpoint, working));
        auto ends = entries("end");
        REQUIRE(ends.size() == 1);
        REQUIRE(ends[0] == Record{"end", "control-1", "first-cfg"});
        REQUIRE_NO_ERROR(closeUnder(endpoint, fresh));
    }

    SECTION("a pipe opened before a change touches a node on its own configuration") {
        // The other half of that hole: binding is lazy per node, so a pipe
        // opened before the change can touch a node for the first time AFTER
        // it - and must build from the configuration ITS frame carried,
        // without that becoming the slot later requests reuse
        auto old = labelConfig("old-cfg");
        Binding early;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, early,
                                     caller("control-1", "user-1"), &old,
                                     "early.txt"));
        REQUIRE(entries("begin").size() == 1);

        // The SAME caller's later frame, on the new configuration: one user,
        // two fingerprints, so only the fingerprint can separate the slots
        auto fresh = labelConfig("fresh-cfg");
        Binding later;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, later,
                                     caller("control-1", "user-1"), &fresh,
                                     "later.txt"));

        // Two slots, each on its own configuration, and the second did not
        // inherit the first's
        auto begins = entries("begin");
        REQUIRE(begins.size() == 2);
        REQUIRE(begins[0] == Record{"begin", "control-1", "old-cfg"});
        REQUIRE(begins[1] == Record{"begin", "control-1", "fresh-cfg"});
        REQUIRE(global->globalKeys().size() == 2);

        REQUIRE_NO_ERROR(closeUnder(endpoint, early));
        REQUIRE_NO_ERROR(closeUnder(endpoint, later));
    }

    SECTION("over the cap, the control's least recently used idle slot is ended") {
        // A control with many callers holds callers x nodes IGlobals, each
        // able to hold connections, clients and a credential. The cap is the
        // bound that does not wait for the idle sweep. Lowered here, because
        // the behaviour is the point and not the scale
        CallerSlotCapScope cap{2};
        auto config = labelConfig("cap-cfg");

        Binding one, two;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, one,
                                     caller("control-1", "user-1"), &config,
                                     "one.txt"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, one));
        async::sleep(5ms);
        Binding second;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, second,
                                     caller("control-1", "user-2"), &config,
                                     "two.txt"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, second));
        REQUIRE(global->globalKeys().size() == 2);
        REQUIRE(entries("end").empty());

        // The third caller takes the place of the idlest, which is the first
        Binding third;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, third,
                                     caller("control-1", "user-3"), &config,
                                     "three.txt"));

        // One end, and it was user-1's: the idlest, not just any
        auto ends = entries("end");
        REQUIRE(ends.size() == 1);
        auto keys = global->globalKeys();
        REQUIRE(keys.size() == 2);
        for (const auto &key : keys) REQUIRE(key.userId != "user-1");
        // And the two that remain are the two that should: user-2 and user-3
        std::vector<std::string> users;
        for (const auto &key : keys) users.push_back(std::string(key.userId));
        std::sort(users.begin(), users.end());
        REQUIRE(users == std::vector<std::string>{"user-2", "user-3"});
        REQUIRE_NO_ERROR(closeUnder(endpoint, third));
    }

    SECTION("the same configuration again builds nothing new and ends nothing") {
        // Every open carries a configuration and its fingerprint, so a key
        // that got this wrong would build - or end - an IGlobal per request
        Binding a, b;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a,
                                   caller("control-1", "user-1"), "same-cfg",
                                   "a.txt"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, a));
        REQUIRE_NO_ERROR(openUnder(test, endpoint, b,
                                   caller("control-1", "user-1"), "same-cfg",
                                   "b.txt"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, b));

        REQUIRE(entries("begin").size() == 1);
        REQUIRE(entries("end").empty());
    }

    SECTION("with every slot busy the new caller is served over the cap, never refused") {
        // The cap is SOFT and this is the case that says so. Both slots are
        // held, so there is nothing the cap may take - and honest work is
        // neither refused nor made to wait for another caller to finish
        CallerSlotCapScope cap{2};
        auto config = labelConfig("over-cfg");

        Binding one, two;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, one,
                                     caller("control-1", "user-1"), &config,
                                     "one.txt"));
        REQUIRE_NO_ERROR(openStamped(test, endpoint, two,
                                     caller("control-1", "user-2"), &config,
                                     "two.txt"));

        Binding third;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, third,
                                     caller("control-1", "user-3"), &config,
                                     "three.txt"));

        REQUIRE(entries("end").empty());
        REQUIRE(global->globalKeys().size() == 3);

        REQUIRE_NO_ERROR(closeUnder(endpoint, one));
        REQUIRE_NO_ERROR(closeUnder(endpoint, two));
        REQUIRE_NO_ERROR(closeUnder(endpoint, third));
    }

    SECTION("callers arriving together at the cap all get a slot") {
        // Check and insert are separate critical sections, so concurrent
        // first touches can pass the check together and the control can end
        // up over the cap. That is the stated bound rather than a defect -
        // what must NOT happen is a refusal, a wait, or a caller served
        // someone else's IGlobal
        CallerSlotCapScope cap{2};
        setBeginDelay(0.2);

        std::mutex resultsLock;
        std::vector<Error> results;
        auto worker = [&](const char *user) {
            Binding binding;
            auto config = labelConfig("race-cfg");
            auto ccode = openStamped(test, endpoint, binding,
                                     caller("control-1", user), &config, user);
            if (!ccode) ccode = closeUnder(endpoint, binding);
            std::lock_guard<std::mutex> guard(resultsLock);
            results.push_back(ccode);
        };

        async::Thread a{_location, "cap-a", worker, "user-1"};
        async::Thread b{_location, "cap-b", worker, "user-2"};
        async::Thread c{_location, "cap-c", worker, "user-3"};
        REQUIRE_NO_ERROR(a.start());
        REQUIRE_NO_ERROR(b.start());
        REQUIRE_NO_ERROR(c.start());
        REQUIRE_NO_ERROR(a.join());
        REQUIRE_NO_ERROR(b.join());
        REQUIRE_NO_ERROR(c.join());

        REQUIRE(results.size() == 3);
        for (auto &result : results) REQUIRE_NO_ERROR(result);

        // Three callers, three IGlobals built: nobody was refused and nobody
        // was handed another caller's. How many SURVIVE depends on what the
        // cap managed to evict and when, so the case does not pin it
        REQUIRE(entries("begin").size() == 3);
        auto seen = records("seen");
        REQUIRE(seen.size() == 3);
        REQUIRE_FALSE(global->globalKeys().empty());
    }

    SECTION("a caller already holding a slot at the cap is not torn down and rebuilt") {
        // The bug this exists for: at the cap, choosing the least recently
        // used idle slot on EVERY request can choose the returning caller's
        // own, ending and rebuilding its IGlobal on every call. A caller
        // whose slot is already there needs no room made, so nothing goes
        CallerSlotCapScope cap{2};
        auto config = labelConfig("again-cfg");

        Binding one, two;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, one,
                                     caller("control-1", "user-1"), &config,
                                     "one.txt"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, one));
        async::sleep(5ms);
        REQUIRE_NO_ERROR(openStamped(test, endpoint, two,
                                     caller("control-1", "user-2"), &config,
                                     "two.txt"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, two));
        REQUIRE(entries("begin").size() == 2);

        // user-1 comes back, and is the idlest: it must be served by the
        // slot it already has, not by a fresh one
        Binding again;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, again,
                                     caller("control-1", "user-1"), &config,
                                     "again.txt"));

        REQUIRE(entries("end").empty());
        REQUIRE(entries("begin").size() == 2);
        REQUIRE(global->globalKeys().size() == 2);
        REQUIRE_NO_ERROR(closeUnder(endpoint, again));
    }

    SECTION("a slot a binding holds is never taken to make room") {
        // Honest work is never refused, or ended, to let another caller in
        CallerSlotCapScope cap{1};
        auto config = labelConfig("busy-cfg");

        Binding busy;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, busy,
                                     caller("control-1", "user-1"), &config,
                                     "busy.txt"));

        // Its binding is open, so the cap has nothing it may take: the new
        // caller's slot is built beside it
        Binding other;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, other,
                                     caller("control-1", "user-2"), &config,
                                     "other.txt"));

        REQUIRE(entries("end").empty());
        REQUIRE(global->globalKeys().size() == 2);

        REQUIRE_NO_ERROR(closeUnder(endpoint, busy));
        REQUIRE_NO_ERROR(closeUnder(endpoint, other));
    }

    SECTION("a caller's glb names its control") {
        auto config = labelConfig("x-cfg");
        Binding x;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, x, caller("control-x", ""), &config,
                                     "x.txt"));

        auto begins = entries("begin");
        REQUIRE(begins.size() == 1);
        REQUIRE(begins[0] == Record{"begin", "control-x", "x-cfg"});
        auto keys = global->globalKeys();
        REQUIRE(keys.size() == 1);
        REQUIRE(keys[0].controlId == "control-x");
        REQUIRE_NO_ERROR(closeUnder(endpoint, x));
    }

    SECTION("a write for a control whose configuration never reached the engine is refused") {
        Binding a;
        REQUIRE_ERROR(openUnder(test, endpoint, a, caller("control-x", "user-x"), nullptr),
                      Ec::InvalidCommand,
                      "no frame of this control has carried one");
        REQUIRE(entries("begin").empty());
        REQUIRE(global->globalKeys().empty());
        REQUIRE_NO_ERROR(endpoint->putPipe(a.pipe));

        // The next open with its config builds it
        Binding again;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, again, caller("control-x", "user-x"), "x-cfg"));
        REQUIRE(entries("begin").size() == 1);
        REQUIRE_NO_ERROR(closeUnder(endpoint, again));
    }

    SECTION("the engine tells the IGlobal which node it is and which binding is building it") {
        // What a credential request carries. A node asks for its credential
        // in beginGlobal, and the request names this node and the binding
        // whose request is building the slot - neither of which the IGlobal
        // can know by itself, and neither of which may come from node code.
        // Driven through the real bindings rather than a Python double,
        // because what matters is what the ENGINE writes
        auto config = labelConfig("asking-cfg");
        Binding a;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, a,
                                     caller("control-1", "user-1"), &config,
                                     "a.txt"));

        auto asked = askedAs("asking");
        REQUIRE(asked.size() == 1);
        REQUIRE(asked[0].first == kNodeType);
        REQUIRE_FALSE(asked[0].second.empty());
        REQUIRE(asked[0].second == "cid-user-1");

        // And once the build has returned the binding is GONE, so a
        // credential asked for later finds none to borrow rather than
        // borrowing one that has ended
        auto left = askedAs("after");
        REQUIRE(left.size() == 1);
        REQUIRE(left[0].first == kNodeType);
        REQUIRE(left[0].second.empty());

        REQUIRE_NO_ERROR(closeUnder(endpoint, a));
    }

    SECTION("the engine tells the INSTANCE which node it is, not only the IGlobal") {
        // A credential request from a node instance has to name the node
        // asking, and the instance cannot read the IGlobal's copy: the
        // attribute lookup does not reach through. Before the engine wrote
        // it here, self.server.credentials() from an instance was refused
        // before anything was sent, with no node to name
        auto config = labelConfig("owner-cfg");
        Binding a;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, a,
                                     caller("control-1", "user-1"), &config,
                                     "a.txt"));

        auto owners = askedAs("owners");
        REQUIRE(owners.size() == 1);
        // The instance's own, written by the ENGINE and not by the test
        REQUIRE(owners[0].first == kNodeType);
        // The same node the IGlobal was told, so the two never disagree
        REQUIRE(owners[0].second == kNodeType);

        REQUIRE_NO_ERROR(closeUnder(endpoint, a));
    }

    SECTION("a beginGlobal that KEEPS self and then raises leaves no binding on it") {
        // The build's binding is the one a credential request would name.
        // A node that hands itself to a helper and then fails would
        // otherwise leave that dead binding on an object which outlives the
        // build, so the helper's next request would name a request that has
        // ended - and be billed to it - instead of naming none
        auto config = labelConfig("raise-cfg");
        setBeginRaise(true);
        util::Guard stopRaising{[] {}, [] { setBeginRaise(false); }};

        Binding a;
        const auto ccode = openStamped(test, endpoint, a,
                                       caller("control-1", "user-1"), &config,
                                       "a.txt");
        // The build failed, which is the point: the open carries it out
        REQUIRE(ccode);

        // beginGlobal saw the binding, as it must
        auto asked = askedAs("asking");
        REQUIRE(asked.size() == 1);
        REQUIRE(asked[0].second == "cid-user-1");

        // And the object the node kept is left holding NONE of it
        _block() {
            rocketride::python::LockPython lock;
            const py::object keptGlobal =
                py::module_::import(kNodePackage).attr("kept")["global"];
            const py::object binding = keptGlobal.attr("_rr_binding");
            REQUIRE(binding.is_none());
            // The node it is stays: only the binding is for one request
            REQUIRE(py::cast<std::string>(keptGlobal.attr("_rr_node"))
                    == std::string(kNodeType));
        }
    }

    // A LEAF LISTED AS SEALED WITH NO VALUE BESIDE IT HAS NO SECTION HERE
    // ANY MORE. It pinned `refuseSealedOnlyValues`, which this change
    // deletes with every other reader of a sealed block: a setting that has
    // no value anywhere is still refused, but by the ordinary required-key
    // check every setting gets, which is not about sealed blocks and never
    // was. Its message is that check's, not this one's, so the section is
    // not rewritten against a sentence guessed from the diff - it returns
    // when a build of this branch can say what the refusal actually is.

    SECTION("a leaf listed as sealed WITH a value beside it builds, the block ignored") {
        // The ordinary case for a pipeline saved since the sealing stopped,
        // and for one whose secret moved to a connection: nothing is
        // missing, so the listing is simply not interesting
        auto config = sealedLabel("s3cret-label", true);

        Binding a;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, a,
                                     caller("control-a", "user-a"), &config,
                                     "a.txt"));
        auto begins = entries("begin");
        REQUIRE(begins.size() == 1);
        REQUIRE(begins[0] == Record{"begin", "control-a", "s3cret-label"});
        REQUIRE_NO_ERROR(closeUnder(endpoint, a));
    }

    SECTION("a secureParameters of ANY shape is ignored, and the build goes on") {
        // THE OTHER WAY ROUND FROM WHAT THIS SECTION USED TO SAY. It
        // refused a block of the wrong shape here, through
        // validateSecureParameters on the setConfig path; nothing reads the
        // block on any path now, so its shape cannot be wrong - it is data
        // the engine carries and never opens.
        //
        // Both shapes the old report named, and the leaf has its plain
        // value, so there is nothing missing for the ordinary required-key
        // check to refuse either
        for (const auto &block :
             {json::Value{"a string"}, R"(["a","list"])"_json}) {
            json::Value config = json::objectValue;
            config["label"] = "plain-label";
            config["secureParameters"] = block;

            Binding a;
            REQUIRE_NO_ERROR(openStamped(test, endpoint, a,
                                         caller("control-a", "user-a"),
                                         &config, "a.txt"));
            // The LAST row, not the only one: the node's log accumulates
            // across both shapes, and the two configs differ only in the
            // block the engine ignores - so whether the second open builds
            // a slot or joins the first one's, the row to read is the one
            // this open produced
            auto begins = entries("begin");
            REQUIRE_FALSE(begins.empty());
            REQUIRE(begins.back() == Record{"begin", "control-a", "plain-label"});
            REQUIRE_NO_ERROR(closeUnder(endpoint, a));
        }
    }

    SECTION("a binding without a caller binds the default slot on the task's config") {
        Binding none;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, none, Stamp{}, nullptr));
        auto begins = entries("begin");
        REQUIRE(begins.size() == 1);
        REQUIRE(begins[0] == Record{"begin", "", kTaskLabel});
        REQUIRE_NO_ERROR(closeUnder(endpoint, none));
    }

    SECTION("the sweep ends an idle caller's slot once and the next open rebuilds it") {
        Binding a;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a, caller("control-a", "user-a"), "a-cfg"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, a));

        sweepNow();
        auto ends = entries("end");
        REQUIRE(ends.size() == 1);
        REQUIRE(ends[0] == Record{"end", "control-a", "a-cfg"});
        REQUIRE(global->globalKeys().empty());

        // A second sweep has nothing to end
        sweepNow();
        REQUIRE(entries("end").size() == 1);

        // The next open rebuilds it from THAT open's config
        Binding again;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, again, caller("control-a", "user-a"), "a-cfg-2"));
        auto begins = entries("begin");
        REQUIRE(begins.size() == 2);
        REQUIRE(begins[1] == Record{"begin", "control-a", "a-cfg-2"});
        REQUIRE_NO_ERROR(closeUnder(endpoint, again));
    }

    SECTION("stopping the sweep waits until the node's endGlobal has ended") {
        Binding a;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a, caller("control-a", "user-a"), "a-cfg"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, a));
        backdate(global);

        // The sweep thread is inside endGlobal, which ends only after the
        // stop has been asked for
        holdEnd("stop");
        SweepPeriodScope period{1ms};
        REQUIRE(insideEnd());
        REQUIRE(entries("ended").empty());

        REQUIRE(IPythonGlobalBase::stopSweep(60s));
        REQUIRE(entries("ended").size() == 1);

        // No thread is left, so a second stop has nothing to wait for
        REQUIRE(IPythonGlobalBase::stopSweep(0ms));
    }

    SECTION("stopping the sweep gives up at its bound while an endGlobal hangs") {
        Binding a, b;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a, caller("control-a", "user-a"), "a-cfg", "a.txt"));
        REQUIRE_NO_ERROR(openUnder(test, endpoint, b, caller("control-b", "user-b"), "b-cfg", "b.txt"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, a));
        REQUIRE_NO_ERROR(closeUnder(endpoint, b));
        backdate(global);

        holdEnd("gate");
        util::Guard release{[] {}, [] { letEndGo(); }};
        SweepPeriodScope period{1ms};
        REQUIRE(insideEnd());

        // The node hangs: the stop gives up, every time it is asked
        REQUIRE_FALSE(IPythonGlobalBase::stopSweep(1ms));
        REQUIRE_FALSE(IPythonGlobalBase::stopSweep(1ms));
        REQUIRE(entries("ended").empty());

        // The node goes on: a later stop finishes what the first one asked
        letEndGo();
        REQUIRE(IPythonGlobalBase::stopSweep(60s));
        REQUIRE(entries("ended").size() == 1);

        // The sweep was asked to stop inside the first endGlobal, so it did
        // not begin the second
        REQUIRE(entries("end").size() == 1);
        REQUIRE(global->globalKeys().size() == 1);
    }

    SECTION("a node global built after a stop starts the sweep again, for the ones that stayed too") {
        Binding a;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a, caller("control-a", "user-a"), "a-cfg"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, a));
        REQUIRE(IPythonGlobalBase::stopSweep(60s));
        REQUIRE(global->globalKeys().size() == 1);

        IFilterTest later({"pipe", "bottom"}, taskConfig);
        REQUIRE_NO_ERROR(later.connect());

        backdate(global);
        holdEnd("stop");
        SweepPeriodScope period{1ms};
        REQUIRE(insideEnd());
        REQUIRE(IPythonGlobalBase::stopSweep(60s));
        REQUIRE(entries("ended").size() == 1);
        REQUIRE(global->globalKeys().empty());
    }

    SECTION("the config a node keeps past the sweep is its own: connConfig and config outlive the slot") {
        // The node stashes glb.connConfig (the owned dict) and self.config
        // (the ConfigView resolved from it) at module scope
        setStash(true);
        util::Guard unstash{[] {}, [] { setStash(false); }};
        Binding a;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a, caller("control-a", "user-a"), "a-cfg"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, a));

        // The sweep ends the key and erases its slot: the engine releases
        // the IGlobal and its glb, and a python garbage pass collects
        // whatever nothing holds any more
        sweepNow();
        REQUIRE(entries("end").size() == 1);
        REQUIRE(global->globalKeys().empty());
        {
            rocketride::python::LockPython lock;
            py::module_::import("gc").attr("collect")();
        }

        // Both still answer the values the open carried: they are the
        // node's own objects, nothing in them pointed into the slot
        {
            rocketride::python::LockPython lock;
            auto stashed = py::module_::import(kNodePackage).attr("kept");
            REQUIRE(py::cast<std::string>(stashed["connConfig"]["label"]) == "a-cfg");
            REQUIRE(py::isinstance<py::dict>(stashed["connConfig"]));
            auto config = stashed["config"];
            REQUIRE(py::cast<std::string>(config.attr("label")) == "a-cfg");

            // The reserved config.node record: the node's identity as the
            // engine filled it (plan 5.6.4). The IGlobal belongs to one
            // caller of one control, so controlId NAMES that control
            auto node = config.attr("node");
            REQUIRE(py::cast<std::string>(node.attr("id")) == kNodeType);
            REQUIRE(py::cast<std::string>(node.attr("name")) == kNodeType);
            REQUIRE(py::cast<std::string>(node.attr("provider")) == kNodeType);
            REQUIRE(py::cast<std::string>(node.attr("physicalType")) == "python");
            REQUIRE(py::cast<std::string>(node.attr("controlId")) == "control-a");
            REQUIRE(py::isinstance<py::int_>(node.attr("capabilities")));
            stashed.attr("clear")();
        }
    }

    SECTION("a slot with an open binding is never swept") {
        Binding a;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a, caller("control-a", "user-a"), "a-cfg"));

        sweepNow();
        REQUIRE(entries("end").empty());
        REQUIRE(global->globalKeys().size() == 1);

        REQUIRE_NO_ERROR(closeUnder(endpoint, a));
        sweepNow();
        REQUIRE(entries("end").size() == 1);
    }

    SECTION("an endGlobal that raises is logged to ops and the slot is erased anyway") {
        Binding a;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a, caller("control-a", "user-a"), "a-cfg"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, a));
        raiseOnEnd("a-cfg");

        auto &monitor = ::rocketride::config::monitor();
        const auto errorsBefore = monitor->errors().size();

        sweepNow();
        REQUIRE(entries("end").size() == 1);
        REQUIRE(monitor->errors().size() == errorsBefore + 1);
        REQUIRE(Text{monitor->errors().back().message()}.contains(
            "endGlobal failed for a-cfg"));
        REQUIRE(global->globalKeys().empty());

        // The next open rebuilds it
        Binding again;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, again, caller("control-a", "user-a"), "a-cfg"));
        REQUIRE(entries("begin").size() == 2);
        REQUIRE_NO_ERROR(closeUnder(endpoint, again));
    }

    SECTION("concurrent bindings of one caller build its IGlobal once") {
        // A slow beginGlobal keeps the build window open while the second
        // binding arrives; it must wait on the slot, not build a second one
        setBeginDelay(0.3);

        std::mutex resultsLock;
        std::vector<Error> results;
        auto worker = [&](const char *name) {
            Binding binding;
            auto ccode = openUnder(test, endpoint, binding, caller("control-a", "user-a"), "a-cfg", name);
            if (!ccode) ccode = closeUnder(endpoint, binding);
            std::lock_guard<std::mutex> guard(resultsLock);
            results.push_back(ccode);
        };

        async::Thread one{_location, "ctl-one", worker, "one.txt"};
        async::Thread two{_location, "ctl-two", worker, "two.txt"};
        REQUIRE_NO_ERROR(one.start());
        REQUIRE_NO_ERROR(two.start());
        REQUIRE_NO_ERROR(one.join());
        REQUIRE_NO_ERROR(two.join());

        REQUIRE(results.size() == 2);
        for (auto &result : results) REQUIRE_NO_ERROR(result);

        REQUIRE(entries("begin").size() == 1);
        auto seen = records("seen");
        REQUIRE(seen.size() == 2);
        REQUIRE(std::get<2>(seen[0]) == "user-a");
        REQUIRE(std::get<2>(seen[1]) == "user-a");
        REQUIRE(global->globalKeys().size() == 1);
    }

    SECTION("a released control's idle IGlobal ends at once and the next open builds a new one") {
        Binding a;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a, caller("control-a", "user-a"), "a-cfg"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, a));
        REQUIRE(entries("end").empty());

        // No binding holds it: the release ends it now, no sweep needed
        releaseNow("control-a");
        auto ends = entries("end");
        REQUIRE(ends.size() == 1);
        REQUIRE(ends[0] == Record{"end", "control-a", "a-cfg"});
        REQUIRE(global->globalKeys().empty());

        // A second release has nothing to end
        releaseNow("control-a");
        REQUIRE(entries("end").size() == 1);

        // The next open builds a fresh IGlobal: beginGlobal runs again
        Binding again;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, again, caller("control-a", "user-a"), "a-cfg-2"));
        auto begins = entries("begin");
        REQUIRE(begins.size() == 2);
        REQUIRE(begins[1] == Record{"begin", "control-a", "a-cfg-2"});
        REQUIRE_NO_ERROR(closeUnder(endpoint, again));
    }

    SECTION("a held IGlobal ends at its last binding's release, not before") {
        Binding a1, a2;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a1, caller("control-a", "user-a"), "a-cfg", "a1.txt"));
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a2, caller("control-a", "user-a"), "a-cfg", "a2.txt"));

        // Two bindings hold it: the release only marks it
        releaseNow("control-a");
        REQUIRE(entries("end").empty());
        REQUIRE(global->globalKeys().size() == 1);

        // The first binding's release leaves it to the second
        REQUIRE_NO_ERROR(closeUnder(endpoint, a1));
        REQUIRE(entries("end").empty());
        REQUIRE(global->globalKeys().size() == 1);

        // The last binding's release ends and erases it
        REQUIRE_NO_ERROR(closeUnder(endpoint, a2));
        REQUIRE(entries("end").size() == 1);
        REQUIRE(global->globalKeys().empty());

        // The next open builds a fresh one, which carries no mark: its own
        // binding's release leaves it for the sweep or another release
        Binding again;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, again, caller("control-a", "user-a"), "a-cfg-2"));
        REQUIRE(entries("begin").size() == 2);
        REQUIRE_NO_ERROR(closeUnder(endpoint, again));
        REQUIRE(entries("end").size() == 1);
        REQUIRE(global->globalKeys().size() == 1);
    }

    SECTION("a release ends only its control; an unknown control and the default slot are untouched") {
        Binding none, b;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, none, Stamp{}, nullptr, "none.txt"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, none));
        REQUIRE_NO_ERROR(openUnder(test, endpoint, b, caller("control-b", "user-b"), "b-cfg", "b.txt"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, b));
        REQUIRE(global->globalKeys().size() == 2);

        // An unknown control does nothing
        releaseNow("control-unknown");
        REQUIRE(entries("end").empty());
        REQUIRE(global->globalKeys().size() == 2);

        // The empty key is the default slot's: never released
        releaseNow("");
        REQUIRE(entries("end").empty());
        REQUIRE(global->globalKeys().size() == 2);

        // The named control goes; the default slot stays
        releaseNow("control-b");
        auto ends = entries("end");
        REQUIRE(ends.size() == 1);
        REQUIRE(ends[0] == Record{"end", "control-b", "b-cfg"});
        auto keys = global->globalKeys();
        REQUIRE(keys.size() == 1);
        REQUIRE(keys[0].controlId.empty());
    }

    SECTION("a released endGlobal that raises is logged to ops and the slot is erased anyway") {
        Binding a;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a, caller("control-a", "user-a"), "a-cfg"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, a));
        raiseOnEnd("a-cfg");

        auto &monitor = ::rocketride::config::monitor();
        const auto errorsBefore = monitor->errors().size();

        releaseNow("control-a");
        REQUIRE(entries("end").size() == 1);
        REQUIRE(monitor->errors().size() == errorsBefore + 1);
        REQUIRE(Text{monitor->errors().back().message()}.contains(
            "endGlobal failed for a-cfg"));
        REQUIRE(global->globalKeys().empty());
    }

    SECTION("a release racing the last binding's release ends the IGlobal exactly once") {
        // Every round builds the key's IGlobal, then releases the key on one
        // thread while the binding lets go on another: whichever runs first,
        // the IGlobal must end, and only once
        constexpr int kRounds = 40;
        for (int round = 0; round < kRounds; ++round) {
            Binding a;
            REQUIRE_NO_ERROR(openUnder(test, endpoint, a, caller("control-a", "user-a"), "a-cfg"));

            Error closed;
            async::Thread releaser{_location, "ctl-release",
                                   [] { releaseNow("control-a"); }};
            REQUIRE_NO_ERROR(releaser.start());
            closed = closeUnder(endpoint, a);
            REQUIRE_NO_ERROR(releaser.join());
            REQUIRE_NO_ERROR(closed);

            REQUIRE(entries("begin").size() == static_cast<size_t>(round + 1));
            REQUIRE(entries("end").size() == static_cast<size_t>(round + 1));
            REQUIRE(global->globalKeys().empty());
        }
    }

    SECTION("the server is told of every slot built, marked for release and ended (>GLB)") {
        // Swap in the capturing monitor for the section (a managed factory
        // Ptr, like the one monitor init installs)
        auto capture = new SlotLineMonitor(
            rocketride::monitor::Monitor::FactoryArgs{"TestConsole"});
        rocketride::Ptr<rocketride::monitor::Monitor> mine(
            capture, [](rocketride::monitor::Monitor *p) { delete p; });
        auto saved = std::move(::rocketride::config::monitor());
        ::rocketride::config::monitor() = std::move(mine);
        util::Guard restore{[] {}, [&] {
                                ::rocketride::config::monitor() = std::move(saved);
                            }};
        auto &lines = capture->lines;

        // Built: one line, naming the whole key and the node
        Binding a;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a, caller("control-a", "user-a"), "a-cfg"));
        REQUIRE(lines.size() == 1);
        REQUIRE(says(lines[0], "built"));
        REQUIRE(says(lines[0], "control-a"));
        REQUIRE(says(lines[0], "org-1"));
        REQUIRE(says(lines[0], "user-a"));
        REQUIRE(says(lines[0], kNodeType));

        // A second binding of the same caller joins the slot: nothing new
        Binding again;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, again, caller("control-a", "user-a"), "a-cfg", "again.txt"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, again));
        REQUIRE(lines.size() == 1);

        // Released while a binding holds it: marked, not ended
        releaseNow("control-a");
        REQUIRE(lines.size() == 2);
        REQUIRE(says(lines[1], "releasing"));
        REQUIRE(says(lines[1], "control-a"));

        // Every line about one slot names its incarnation, the same one
        const uint64_t heldIncarnation = incarnationOf(lines[0]);
        REQUIRE(heldIncarnation != 0);
        REQUIRE(incarnationOf(lines[1]) == heldIncarnation);

        // The same caller claims again while the released slot is still
        // held: a new slot of the same key is built, with an incarnation of
        // its own
        Binding fresh;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, fresh, caller("control-a", "user-a"), "a-cfg", "fresh.txt"));
        REQUIRE(lines.size() == 3);
        REQUIRE(says(lines[2], "built"));
        REQUIRE(says(lines[2], "control-a"));
        const uint64_t freshIncarnation = incarnationOf(lines[2]);
        REQUIRE(freshIncarnation != 0);
        REQUIRE(freshIncarnation != heldIncarnation);

        // The held one's last binding lets go: IT ended, by the release, and
        // the line names it, not the new one
        REQUIRE_NO_ERROR(closeUnder(endpoint, a));
        REQUIRE(lines.size() == 4);
        REQUIRE(says(lines[3], "ended"));
        REQUIRE(says(lines[3], "released"));
        REQUIRE(incarnationOf(lines[3]) == heldIncarnation);

        // The new one ends by a release of its own, under its own incarnation
        REQUIRE_NO_ERROR(closeUnder(endpoint, fresh));
        releaseNow("control-a");
        REQUIRE(lines.size() == 5);
        REQUIRE(says(lines[4], "ended"));
        REQUIRE(says(lines[4], "released"));
        REQUIRE(incarnationOf(lines[4]) == freshIncarnation);

        // Idle: built, then ended by the sweep
        Binding b;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, b, caller("control-b", "user-b"), "b-cfg", "b.txt"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, b));
        sweepNow();
        REQUIRE(lines.size() == 7);
        REQUIRE(says(lines[5], "built"));
        REQUIRE(says(lines[5], "control-b"));
        REQUIRE(says(lines[6], "ended"));
        REQUIRE(says(lines[6], "idle"));
        REQUIRE(incarnationOf(lines[5]) != 0);
        REQUIRE(incarnationOf(lines[6]) == incarnationOf(lines[5]));

        // Over the cap: the idle slot that makes room is ended as capped,
        // before the arriving caller's slot is built
        _block() {
            CallerSlotCapScope cap(1);
            Binding first, second;
            REQUIRE_NO_ERROR(openUnder(test, endpoint, first, caller("control-c", "user-1"), "c-cfg", "c1.txt"));
            REQUIRE_NO_ERROR(closeUnder(endpoint, first));
            REQUIRE_NO_ERROR(openUnder(test, endpoint, second, caller("control-c", "user-2"), "c-cfg", "c2.txt"));
            REQUIRE_NO_ERROR(closeUnder(endpoint, second));
            REQUIRE(lines.size() == 10);
            REQUIRE(says(lines[7], "built"));
            REQUIRE(says(lines[7], "user-1"));
            REQUIRE(says(lines[8], "ended"));
            REQUIRE(says(lines[8], "capped"));
            REQUIRE(says(lines[8], "user-1"));
            REQUIRE(incarnationOf(lines[8]) == incarnationOf(lines[7]));
            REQUIRE(says(lines[9], "built"));
            REQUIRE(says(lines[9], "user-2"));
            REQUIRE(incarnationOf(lines[9]) != 0);
            REQUIRE(incarnationOf(lines[9]) != incarnationOf(lines[7]));
        }

        // The endpoint ending ends what is left, and says so
        REQUIRE_NO_ERROR(test.disconnect());
        REQUIRE(lines.size() == 11);
        REQUIRE(says(lines[10], "ended"));
        REQUIRE(says(lines[10], "endpoint"));
        REQUIRE(says(lines[10], "user-2"));
        REQUIRE(incarnationOf(lines[10]) == incarnationOf(lines[9]));
    }

    SECTION("a slot whose build fails is never announced (>GLB)") {
        auto capture = new SlotLineMonitor(
            rocketride::monitor::Monitor::FactoryArgs{"TestConsole"});
        rocketride::Ptr<rocketride::monitor::Monitor> mine(
            capture, [](rocketride::monitor::Monitor *p) { delete p; });
        auto saved = std::move(::rocketride::config::monitor());
        ::rocketride::config::monitor() = std::move(mine);
        util::Guard restore{[] {}, [&] {
                                ::rocketride::config::monitor() = std::move(saved);
                            }};

        setBeginRaise(true);
        util::Guard stopRaising{[] {}, [] { setBeginRaise(false); }};

        // The build failed, which is the point: it is no slot, so the server
        // is told nothing of it
        auto config = labelConfig("d-cfg");
        Binding failed;
        const auto ccode = openStamped(test, endpoint, failed,
                                       caller("control-d", "user-d"), &config,
                                       "d.txt");
        REQUIRE(ccode);
        REQUIRE(capture->lines.empty());
        REQUIRE_NO_ERROR(endpoint->putPipe(failed.pipe));

        // The next open builds it, and only that slot is announced, with
        // its incarnation
        setBeginRaise(false);
        Binding built;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, built,
                                     caller("control-d", "user-d"), &config,
                                     "d2.txt"));
        REQUIRE(capture->lines.size() == 1);
        REQUIRE(says(capture->lines[0], "built"));
        REQUIRE(incarnationOf(capture->lines[0]) != 0);
        REQUIRE_NO_ERROR(closeUnder(endpoint, built));
    }

    SECTION("ending the endpoint ends every caller's IGlobal") {
        Binding a, b;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a, caller("control-a", "user-a"), "a-cfg", "a.txt"));
        REQUIRE_NO_ERROR(openUnder(test, endpoint, b, caller("control-b", "user-b"), "b-cfg", "b.txt"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, a));
        REQUIRE_NO_ERROR(closeUnder(endpoint, b));

        REQUIRE_NO_ERROR(test.disconnect());
        auto ends = entries("end");
        REQUIRE(ends.size() == 2);
    }

    // The global outlives the endpoint in a section that did not disconnect
    global.reset();
}

TEST_CASE("store::pythonGlobal::initOnlySubmodules") {
    constexpr const char *kInitNodeType = "init_only_node";
    constexpr const char *kInitNodePkg = "initonly_test";

    {
        rocketride::python::LockPython lock;
        py::exec(R"PY(
import importlib.machinery, sys, types
from rocketlib import IGlobalBase, IValidatorBase

class IGlobal(IGlobalBase):
    pass

class IValidator(IValidatorBase):
    pass

pkg = types.ModuleType('initonly_test')
pkg.__spec__ = importlib.machinery.ModuleSpec('initonly_test', None)
pkg.__path__ = []
pkg.IGlobal = IGlobal
pkg.IValidator = IValidator
sys.modules['initonly_test'] = pkg
)PY");
    }
    util::Guard cleanPython{[] {}, [&] {
        rocketride::python::LockPython lock;
        auto mods = py::module_::import("sys").attr("modules");
        for (const char *name : {"initonly_test", "initonly_test.IGlobal",
                                 "initonly_test.IValidator"}) {
            if (mods.contains(name)) mods.attr("pop")(name);
        }
    }};

    json::Value def = R"({
        "title": "init_only_node",
        "protocol": "init_only_node://",
        "path": "initonly_test",
        "prefix": "init_only_node",
        "register": "filter",
        "node": "python",
        "classType": ["text"],
        "capabilities": [],
        "lanes": {"text": ["text"]},
        "propertyDefinitions": {},
        "properties": [],
        "icon": "data:image/svg+xml;base64,PHN2Zy8+"
    })"_json;
    json::Value defs = json::arrayValue;
    defs.append(def);
    auto scope = IServices::withCustomServices(defs);
    REQUIRE_NO_ERROR(scope);

    auto factoryGlobal =
        Factory::makeFactory<rocketride::store::filter::python::IFilterGlobal,
                             IPythonGlobalBase>(kInitNodeType);
    REQUIRE_NO_ERROR(Factory::registerFactory(factoryGlobal));
    util::Guard deregister{[] {}, [&] {
        Factory::deregisterFactory(factoryGlobal);
    }};

    auto makeEndpoint = [](OPEN_MODE mode) -> ErrorOr<ServiceEndpoint> {
        json::Value jobConfig = R"({
            "type": "pipeline",
            "nodeId": "d24eca5f-apag-4029-aa90-75fd61fd856e",
            "config": {"keystore": "kvsfile://data/keystore.json", "service": {}}
        })"_json;
        jobConfig["taskId"] = _ts(Uuid::create());
        json::Value nullConfig = R"({
            "key": "rocketride.null://Null",
            "name": "Null endpoint",
            "type": "rocketride.null",
            "mode": "target",
            "parameters": {}
        })"_json;
        return IServiceEndpoint::getTargetEndpoint(
            {.jobConfig = jobConfig,
             .taskConfig = jobConfig["config"],
             .serviceConfig = nullConfig,
             .openMode = mode,
             .stackOnly = true});
    };

    json::Value cfg = json::objectValue;
    const IPipeType pipeType{kInitNodeType, 0, kInitNodeType, kInitNodeType,
                             cfg};

    SECTION("IGlobal defined only on package fails in PIPELINE mode") {
        auto endpoint = makeEndpoint(OPEN_MODE::PIPELINE);
        REQUIRE_NO_ERROR(endpoint);
        util::Guard endEp{[] {}, [&] { (*endpoint)->endEndpoint(); }};

        auto global =
            Factory::make<IServiceFilterGlobal>(_location, pipeType, *endpoint);
        REQUIRE_NO_ERROR(global);
        auto ccode = (*global)->beginFilterGlobal();
        REQUIRE(ccode == Ec::InvalidModule);
        const Text msg = ccode.message();
        REQUIRE(msg.contains("IGlobal"));
        REQUIRE(msg.contains("initonly_test.IGlobal"));
        REQUIRE(msg.contains("__init__.py"));
    }

    SECTION("IValidator defined only on package fails in CONFIG mode") {
        auto endpoint = makeEndpoint(OPEN_MODE::CONFIG);
        REQUIRE_NO_ERROR(endpoint);
        util::Guard endEp{[] {}, [&] { (*endpoint)->endEndpoint(); }};

        auto global =
            Factory::make<IServiceFilterGlobal>(_location, pipeType, *endpoint);
        REQUIRE_NO_ERROR(global);
        auto ccode = (*global)->validateConfig();
        REQUIRE(ccode == Ec::InvalidModule);
        const Text msg = ccode.message();
        REQUIRE(msg.contains("IValidator"));
        REQUIRE(msg.contains("initonly_test.IValidator"));
        REQUIRE(msg.contains("__init__.py"));
    }

    SECTION("package without IGlobal or IValidator falls back cleanly") {
        {
            rocketride::python::LockPython lock;
            auto pkg = py::module_::import(kInitNodePkg);
            py::delattr(pkg, "IGlobal");
            py::delattr(pkg, "IValidator");
        }

        {
            auto endpoint = makeEndpoint(OPEN_MODE::PIPELINE);
            REQUIRE_NO_ERROR(endpoint);
            util::Guard endEp{[] {}, [&] { (*endpoint)->endEndpoint(); }};

            auto global = Factory::make<IServiceFilterGlobal>(
                _location, pipeType, *endpoint);
            REQUIRE_NO_ERROR(global);
            REQUIRE_NO_ERROR((*global)->beginFilterGlobal());
            REQUIRE_NO_ERROR((*global)->endFilterGlobal());
        }
        {
            auto endpoint = makeEndpoint(OPEN_MODE::CONFIG);
            REQUIRE_NO_ERROR(endpoint);
            util::Guard endEp{[] {}, [&] { (*endpoint)->endEndpoint(); }};

            auto global = Factory::make<IServiceFilterGlobal>(
                _location, pipeType, *endpoint);
            REQUIRE_NO_ERROR(global);
            REQUIRE_NO_ERROR((*global)->validateConfig());
        }
    }
}

TEST_CASE("store::pythonEndpoint::rrNodeFromConfig") {
    constexpr const char *kEpProvider = "ep_rrnode_test";
    constexpr const char *kEpPkg = "ep_rrnode_pkg";

    {
        rocketride::python::LockPython lock;
        py::exec(R"PY(
import importlib.machinery, sys, types
from rocketlib import IEndpointBase

seen_nodes = []

class IEndpoint(IEndpointBase):
    def beginEndpoint(self):
        seen_nodes.append(getattr(self, '_rr_node', None))

pkg = types.ModuleType('ep_rrnode_pkg')
pkg.__spec__ = importlib.machinery.ModuleSpec('ep_rrnode_pkg', None)
pkg.__path__ = []
pkg.seen_nodes = seen_nodes
sub = types.ModuleType('ep_rrnode_pkg.IEndpoint')
sub.__spec__ = importlib.machinery.ModuleSpec('ep_rrnode_pkg.IEndpoint', None)
sub.IEndpoint = IEndpoint
sys.modules['ep_rrnode_pkg'] = pkg
sys.modules['ep_rrnode_pkg.IEndpoint'] = sub
)PY");
    }
    util::Guard cleanPython{[] {}, [&] {
        rocketride::python::LockPython lock;
        auto mods = py::module_::import("sys").attr("modules");
        for (const char *name : {"ep_rrnode_pkg", "ep_rrnode_pkg.IEndpoint"}) {
            if (mods.contains(name)) mods.attr("pop")(name);
        }
    }};

    json::Value defs = R"([{
        "title": "ep_rrnode_test",
        "protocol": "ep_rrnode_test://",
        "path": "ep_rrnode_pkg",
        "prefix": "ep_rrnode_test",
        "register": "endpoint",
        "node": "python",
        "classType": ["source"],
        "capabilities": [],
        "lanes": {},
        "propertyDefinitions": {},
        "properties": [],
        "icon": "data:image/svg+xml;base64,PHN2Zy8+"
    }])"_json;
    auto scope = IServices::withCustomServices(defs);
    REQUIRE_NO_ERROR(scope);

    auto factoryEndpoint =
        Factory::makeFactory<rocketride::store::filter::python::IFilterEndpoint,
                             IPythonEndpointBase>(kEpProvider);
    REQUIRE_NO_ERROR(Factory::registerFactory(factoryEndpoint));
    util::Guard deregister{[] {}, [&] {
        Factory::deregisterFactory(factoryEndpoint);
    }};

    auto lastSeenNode = [&]() -> std::string {
        rocketride::python::LockPython lock;
        auto list = py::module_::import(kEpPkg).attr("seen_nodes");
        REQUIRE(py::len(list) > 0);
        auto last = list[py::int_(py::len(list) - 1)];
        return last.is_none() ? std::string{} : py::cast<std::string>(last);
    };

    auto makeJob = []() {
        json::Value jobConfig = R"({
            "type": "pipeline",
            "nodeId": "d24eca5f-apag-4029-aa90-75fd61fd856e",
            "config": {"keystore": "kvsfile://data/keystore.json", "service": {}}
        })"_json;
        jobConfig["taskId"] = _ts(Uuid::create());
        return jobConfig;
    };

    auto makeService = []() {
        return R"({
            "key": "ep_rrnode_test://src",
            "name": "ep_rrnode_test",
            "type": "ep_rrnode_test",
            "mode": "Source",
            "parameters": {}
        })"_json;
    };

    SECTION("prefers serviceConfig.credential.node over pipeline.source and provider") {
        auto job = makeJob();
        job["config"]["pipeline"]["source"] = "other_src";
        auto svc = makeService();
        svc["credential"]["node"] = "tg_1";

        auto ep = IServiceEndpoint::getSourceEndpoint(
            {.jobConfig = job,
             .taskConfig = job["config"],
             .serviceConfig = svc,
             .openMode = OPEN_MODE::SOURCE,
             .stackOnly = true});
        REQUIRE_NO_ERROR(ep);
        util::Guard endEp{[] {}, [&] { (*ep)->endEndpoint(); }};
        REQUIRE(lastSeenNode() == "tg_1");
    }

    SECTION("target endpoint ignores pipeline.source and keeps pipeType.id") {
        auto job = makeJob();
        job["config"]["pipeline"]["source"] = "source_1";
        auto svc = makeService();
        svc["mode"] = "target";

        auto ep = IServiceEndpoint::getTargetEndpoint(
            {.jobConfig = job,
             .taskConfig = job["config"],
             .serviceConfig = svc,
             .openMode = OPEN_MODE::TARGET,
             .stackOnly = true});
        REQUIRE_NO_ERROR(ep);
        util::Guard endEp{[] {}, [&] { (*ep)->endEndpoint(); }};
        REQUIRE(lastSeenNode() == kEpProvider);
    }

    SECTION("falls back to taskConfig.pipeline.source when credential is absent") {
        auto job = makeJob();
        job["config"]["pipeline"]["source"] = "discord_1";
        auto svc = makeService();

        auto ep = IServiceEndpoint::getSourceEndpoint(
            {.jobConfig = job,
             .taskConfig = job["config"],
             .serviceConfig = svc,
             .openMode = OPEN_MODE::SOURCE,
             .stackOnly = true});
        REQUIRE_NO_ERROR(ep);
        util::Guard endEp{[] {}, [&] { (*ep)->endEndpoint(); }};
        REQUIRE(lastSeenNode() == "discord_1");
    }

    SECTION("falls back to pipeType.id when neither credential nor pipeline.source is set") {
        auto job = makeJob();
        auto svc = makeService();

        auto ep = IServiceEndpoint::getSourceEndpoint(
            {.jobConfig = job,
             .taskConfig = job["config"],
             .serviceConfig = svc,
             .openMode = OPEN_MODE::SOURCE,
             .stackOnly = true});
        REQUIRE_NO_ERROR(ep);
        util::Guard endEp{[] {}, [&] { (*ep)->endEndpoint(); }};
        REQUIRE(lastSeenNode() == kEpProvider);
    }
}

}  // namespace rocketride::store
