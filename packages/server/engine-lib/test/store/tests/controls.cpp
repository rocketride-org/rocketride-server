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

namespace py = pybind11;
using namespace engine::store::pythonBase;

//-----------------------------------------------------------------------------
// One node, one IGlobal per GLOBAL KEY (plan 4.1 rule 1, C.22): the controls
// whose opens carry the same configuration share a key and one IGlobal. The
// node under test is a Python package injected into sys.modules and
// registered for the test thread as a custom service with its filter
// factories, so nothing in nodes/ is touched. Its IGlobal records every
// beginGlobal / endGlobal with glb.controlId and the label it read from
// glb.connConfig; its IInstance records the label of the global it was
// handed and the control and key of its caller.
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
import time
import types

from rocketlib import IGlobalBase, IInstanceBase, IJson

log = []              # ('begin' | 'end', glb.controlId, label), in order
seen = []             # (IGlobal.label, self.caller.controlId, self.caller.globalKey)
raise_on_end = set()  # labels whose endGlobal raises
state = {'begin_delay': 0.0,  # seconds beginGlobal sleeps: widens the build window
         'stash': False}      # stash glb.connConfig and self.config at MODULE scope
kept = {}             # what beginGlobal stashed: outlives the IGlobal
asking = []           # (self._rr_node, self._rr_binding) as beginGlobal saw them
after = []            # the same two once the build has returned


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
        log.append(('begin', self.glb.controlId, self.label))

    def endGlobal(self):
        log.append(('end', self.glb.controlId, self.label))
        if self.label in raise_on_end:
            raise RuntimeError('endGlobal failed for ' + self.label)


class IInstance(IInstanceBase):
    def beginInstance(self):
        seen.append((self.IGlobal.label, self.caller.controlId, self.caller.globalKey))
        # What the IGlobal is left holding once its build has returned: the
        # node still, the building binding no longer
        after.append((getattr(self.IGlobal, '_rr_node', None),
                      getattr(self.IGlobal, '_rr_binding', None)))


def _module(name, **attrs):
    module = types.ModuleType(name)
    module.__spec__ = importlib.machinery.ModuleSpec(name, None)
    module.__dict__.update(attrs)
    sys.modules[name] = module
    return module


package = _module('ctltest', log=log, seen=seen, raise_on_end=raise_on_end, state=state, kept=kept)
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
    engine::python::LockPython lock;
    py::exec(kNodeSource);
}

// One record of the node's log or seen list
using Record = std::tuple<std::string, std::string, std::string>;

std::vector<Record> records(const char *name) {
    engine::python::LockPython lock;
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
    engine::python::LockPython lock;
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
    engine::python::LockPython lock;
    py::module_::import(kNodePackage).attr("state")["begin_delay"] = seconds;
}

void setStash(bool stash) {
    engine::python::LockPython lock;
    py::module_::import(kNodePackage).attr("state")["stash"] = stash;
}

void raiseOnEnd(const char *label) {
    engine::python::LockPython lock;
    py::module_::import(kNodePackage).attr("raise_on_end").attr("add")(label);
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

// Who a binding comes from, as the server stamps it: the global key its
// IGlobal is shared by and the control it came through. Both empty and no
// config: no caller at all (the default slot)
struct Stamp {
    std::string globalKey;
    std::string controlId;
};

// The control a key's binding comes through when the test names none
Stamp keyed(const std::string &key) {
    return {key, key.empty() ? std::string() : "control-of-" + key};
}

// Takes a pipe, stamps the caller the server would (none when the stamp is
// empty and no config is given) and opens an entry: the first touch of the
// node under that key. A null config is an open without one; otherwise it
// is this node's entry of the open's config list, as stored
Error openStamped(IFilterTest &test, ServiceEndpoint &endpoint,
                  Binding &binding, const Stamp &stamp,
                  const json::Value *nodeConfig, const char *name) {
    auto pipe = endpoint->getPipe(PIPELINE_TRACE_LEVEL::NONE);
    if (!pipe) return pipe.ccode();
    binding.pipe = *pipe;

    if (!stamp.globalKey.empty() || !stamp.controlId.empty() || nodeConfig) {
        engine::python::LockPython lock;
        py::dict caller;
        if (!stamp.globalKey.empty()) caller["globalKey"] = stamp.globalKey;
        caller["controlId"] = stamp.controlId;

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
                engine::python::pyjson::jsonToDict(*nodeConfig);
            caller["config"] = config;
        }
        binding.pipe->caller = caller;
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

// The common case: a binding of `key` (through that key's control) whose
// open carries one plain label. A null label is an open without config
Error openUnder(IFilterTest &test, ServiceEndpoint &endpoint, Binding &binding,
                const std::string &key, const char *label,
                const char *name = "object.txt") {
    if (!label)
        return openStamped(test, endpoint, binding, keyed(key), nullptr, name);

    auto mine = labelConfig(label);
    return openStamped(test, endpoint, binding, keyed(key), &mine, name);
}

// Sets the deployment secret for the life of the scope, then restores it
class ControlSecretScope {
public:
    explicit ControlSecretScope(TextView value) noexcept
        : m_saved(plat::env(crypto::ParamTokenSecretEnv)) {
        plat::setEnv(crypto::ParamTokenSecretEnv, value);
    }
    ~ControlSecretScope() { plat::setEnv(crypto::ParamTokenSecretEnv, m_saved); }

private:
    Text m_saved;
};

// A node config whose label is stored encrypted: no plaintext, the value
// rides the secureParameters token keyed by the leaf path
json::Value encryptedLabel(const char *label, TextView secret) {
    json::Value values = json::objectValue;
    values["label"] = label;

    json::Value config = json::objectValue;
    config["secureParameters"]["secure"].append("label");
    config["secureParameters"]["token"] = crypto::base64Encode(
        *crypto::paramTokenEncrypt(values.stringify(), secret));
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

// The server's release of a key, as the data channel's `release` delivers it
void releaseNow(const char *key) { IPythonGlobalBase::releaseGlobals(key); }

}  // namespace

TEST_CASE("store::controls") {
    // The node: its package, its definition for this thread, its factories
    installNode();
    auto scope = IServices::withCustomServices(nodeDefinition());
    REQUIRE_NO_ERROR(scope);

    auto factoryGlobal =
        Factory::makeFactory<engine::store::filter::python::IFilterGlobal,
                             IPythonGlobalBase>("ctl_node"_itv);
    auto factoryInstance =
        Factory::makeFactory<engine::store::filter::python::IFilterInstance,
                             IPythonInstanceBase>("ctl_node"_itv);
    REQUIRE_NO_ERROR(Factory::registerFactory(factoryGlobal, factoryInstance));
    util::Guard deregister{[] {}, [&] {
                               Factory::deregisterFactory(factoryGlobal,
                                                          factoryInstance);
                           }};

    // The node rides the task file with a configuration of its own: the
    // default slot runs on it, a key's slot on the config its open carries
    json::Value node = json::objectValue;
    node["id"] = kNodeType;
    node["provider"] = kNodeType;
    node["config"]["label"] = kTaskLabel;
    json::Value taskConfig = json::objectValue;
    taskConfig["config"]["service"]["filters"].append(node);

    IFilterTest test({"pipe", "bottom"}, taskConfig);
    REQUIRE_NO_ERROR(test.connect());

    // Nothing per key is built with the endpoint
    REQUIRE(entries("begin").empty());

    // Reach the endpoint and the node's global
    auto first = test.getPipe();
    REQUIRE_NO_ERROR(first);
    auto endpoint = (*first)->endpoint;
    auto global = nodeGlobal(*first);
    REQUIRE(global);
    REQUIRE_NO_ERROR(test.putPipe(*first));
    REQUIRE(entries("begin").empty());

    SECTION("two keys on one node: two IGlobals, each begun with its own config") {
        Binding a, b;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a, "key-a", "a-cfg", "a.txt"));
        REQUIRE_NO_ERROR(openUnder(test, endpoint, b, "key-b", "b-cfg", "b.txt"));

        // A keyed IGlobal names no control: several may share it
        auto begins = entries("begin");
        REQUIRE(begins.size() == 2);
        REQUIRE(begins[0] == Record{"begin", "", "a-cfg"});
        REQUIRE(begins[1] == Record{"begin", "", "b-cfg"});

        // Each binding's instance sees the global of its own key
        auto seen = records("seen");
        REQUIRE(seen.size() == 2);
        REQUIRE(seen[0] == Record{"a-cfg", "control-of-key-a", "key-a"});
        REQUIRE(seen[1] == Record{"b-cfg", "control-of-key-b", "key-b"});

        auto keys = global->globalKeys();
        REQUIRE(keys.size() == 2);

        REQUIRE_NO_ERROR(closeUnder(endpoint, a));
        REQUIRE_NO_ERROR(closeUnder(endpoint, b));

        // Ending the binding does not end the key's global
        REQUIRE(entries("end").empty());
        REQUIRE(global->globalKeys().size() == 2);
    }

    SECTION("the same key twice: one IGlobal, begun once") {
        Binding a1, a2;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a1, "key-a", "a-cfg", "a1.txt"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, a1));
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a2, "key-a", "a-cfg", "a2.txt"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, a2));

        REQUIRE(entries("begin").size() == 1);
        auto seen = records("seen");
        REQUIRE(seen.size() == 2);
        REQUIRE(std::get<2>(seen[0]) == "key-a");
        REQUIRE(std::get<2>(seen[1]) == "key-a");
        REQUIRE(global->globalKeys().size() == 1);
    }

    SECTION("two controls of one key share one IGlobal, begun once") {
        // Two callers' controls whose opens carry the same config: the
        // server gives them one key
        auto config = labelConfig("shared-cfg");
        Binding one, two;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, one, {"key-s", "control-1"},
                                     &config, "one.txt"));
        REQUIRE_NO_ERROR(openStamped(test, endpoint, two, {"key-s", "control-2"},
                                     &config, "two.txt"));

        // One beginGlobal; both instances hold that global, each knowing its
        // own control through its caller
        REQUIRE(entries("begin").size() == 1);
        auto seen = records("seen");
        REQUIRE(seen.size() == 2);
        REQUIRE(seen[0] == Record{"shared-cfg", "control-1", "key-s"});
        REQUIRE(seen[1] == Record{"shared-cfg", "control-2", "key-s"});
        REQUIRE(global->globalKeys().size() == 1);

        REQUIRE_NO_ERROR(closeUnder(endpoint, one));
        REQUIRE_NO_ERROR(closeUnder(endpoint, two));
        REQUIRE(entries("end").empty());
    }

    SECTION("a caller without a global key keeps the slot of its control, and its glb names the control") {
        auto config = labelConfig("x-cfg");
        Binding x;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, x, {"", "control-x"}, &config,
                                     "x.txt"));

        auto begins = entries("begin");
        REQUIRE(begins.size() == 1);
        REQUIRE(begins[0] == Record{"begin", "control-x", "x-cfg"});
        auto keys = global->globalKeys();
        REQUIRE(keys.size() == 1);
        REQUIRE(keys[0] == "control-x");
        REQUIRE_NO_ERROR(closeUnder(endpoint, x));
    }

    SECTION("a write under a key whose open never reached the engine is refused") {
        Binding a;
        REQUIRE_ERROR(openUnder(test, endpoint, a, "key-x", nullptr),
                      Ec::InvalidCommand, "did not reach this engine");
        REQUIRE(entries("begin").empty());
        REQUIRE(global->globalKeys().empty());
        REQUIRE_NO_ERROR(endpoint->putPipe(a.pipe));

        // The next open with its config builds it
        Binding again;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, again, "key-x", "x-cfg"));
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

    SECTION("a secret leaf stored encrypted reaches IGlobal.config decrypted on the build") {
        ControlSecretScope secret{"example-control-token-secret"};
        auto config = encryptedLabel("s3cret-label", "example-control-token-secret");

        Binding a;
        REQUIRE_NO_ERROR(openStamped(test, endpoint, a, keyed("key-a"), &config, "a.txt"));
        auto begins = entries("begin");
        REQUIRE(begins.size() == 1);
        REQUIRE(begins[0] == Record{"begin", "", "s3cret-label"});
        REQUIRE_NO_ERROR(closeUnder(endpoint, a));
    }

    SECTION("a token the deployment secret cannot open fails the build, as the launch did") {
        ControlSecretScope secret{"the-engine-secret"};
        auto config = encryptedLabel("s3cret-label", "another-secret");

        Binding a;
        REQUIRE(openStamped(test, endpoint, a, keyed("key-a"), &config, "a.txt"));
        REQUIRE(entries("begin").empty());
        REQUIRE(global->globalKeys().empty());
        REQUIRE_NO_ERROR(endpoint->putPipe(a.pipe));
    }

    SECTION("a binding without a caller binds the default slot on the task's config") {
        Binding none;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, none, "", nullptr));
        auto begins = entries("begin");
        REQUIRE(begins.size() == 1);
        REQUIRE(begins[0] == Record{"begin", "", kTaskLabel});
        REQUIRE_NO_ERROR(closeUnder(endpoint, none));
    }

    SECTION("the sweep ends an idle key once and the next open rebuilds it") {
        Binding a;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a, "key-a", "a-cfg"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, a));

        sweepNow();
        auto ends = entries("end");
        REQUIRE(ends.size() == 1);
        REQUIRE(ends[0] == Record{"end", "", "a-cfg"});
        REQUIRE(global->globalKeys().empty());

        // A second sweep has nothing to end
        sweepNow();
        REQUIRE(entries("end").size() == 1);

        // The next open rebuilds it from THAT open's config
        Binding again;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, again, "key-a", "a-cfg-2"));
        auto begins = entries("begin");
        REQUIRE(begins.size() == 2);
        REQUIRE(begins[1] == Record{"begin", "", "a-cfg-2"});
        REQUIRE_NO_ERROR(closeUnder(endpoint, again));
    }

    SECTION("the config a node keeps past the sweep is its own: connConfig and config outlive the slot") {
        // The node stashes glb.connConfig (the owned dict) and self.config
        // (the ConfigView resolved from it) at module scope
        setStash(true);
        util::Guard unstash{[] {}, [] { setStash(false); }};
        Binding a;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a, "key-a", "a-cfg"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, a));

        // The sweep ends the key and erases its slot: the engine releases
        // the IGlobal and its glb, and a python garbage pass collects
        // whatever nothing holds any more
        sweepNow();
        REQUIRE(entries("end").size() == 1);
        REQUIRE(global->globalKeys().empty());
        {
            engine::python::LockPython lock;
            py::module_::import("gc").attr("collect")();
        }

        // Both still answer the values the open carried: they are the
        // node's own objects, nothing in them pointed into the slot
        {
            engine::python::LockPython lock;
            auto stashed = py::module_::import(kNodePackage).attr("kept");
            REQUIRE(py::cast<std::string>(stashed["connConfig"]["label"]) == "a-cfg");
            REQUIRE(py::isinstance<py::dict>(stashed["connConfig"]));
            auto config = stashed["config"];
            REQUIRE(py::cast<std::string>(config.attr("label")) == "a-cfg");

            // The reserved config.node record: the node's identity as the
            // engine filled it (plan 5.6.4). A keyed IGlobal names no
            // control: every control of its configuration shares it
            auto node = config.attr("node");
            REQUIRE(py::cast<std::string>(node.attr("id")) == kNodeType);
            REQUIRE(py::cast<std::string>(node.attr("name")) == kNodeType);
            REQUIRE(py::cast<std::string>(node.attr("provider")) == kNodeType);
            REQUIRE(py::cast<std::string>(node.attr("physicalType")) == "python");
            REQUIRE(py::cast<std::string>(node.attr("controlId")).empty());
            REQUIRE(py::isinstance<py::int_>(node.attr("capabilities")));
            stashed.attr("clear")();
        }
    }

    SECTION("a key with an open binding is never swept") {
        Binding a;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a, "key-a", "a-cfg"));

        sweepNow();
        REQUIRE(entries("end").empty());
        REQUIRE(global->globalKeys().size() == 1);

        REQUIRE_NO_ERROR(closeUnder(endpoint, a));
        sweepNow();
        REQUIRE(entries("end").size() == 1);
    }

    SECTION("an endGlobal that raises is logged to ops and the slot is erased anyway") {
        Binding a;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a, "key-a", "a-cfg"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, a));
        raiseOnEnd("a-cfg");

        auto &monitor = ::engine::config::monitor();
        const auto errorsBefore = monitor->errors().size();

        sweepNow();
        REQUIRE(entries("end").size() == 1);
        REQUIRE(monitor->errors().size() == errorsBefore + 1);
        REQUIRE(Text{monitor->errors().back().message()}.contains(
            "endGlobal failed for a-cfg"));
        REQUIRE(global->globalKeys().empty());

        // The next open rebuilds it
        Binding again;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, again, "key-a", "a-cfg"));
        REQUIRE(entries("begin").size() == 2);
        REQUIRE_NO_ERROR(closeUnder(endpoint, again));
    }

    SECTION("concurrent bindings of one key build its IGlobal once") {
        // A slow beginGlobal keeps the build window open while the second
        // binding arrives; it must wait on the slot, not build a second one
        setBeginDelay(0.3);

        std::mutex resultsLock;
        std::vector<Error> results;
        auto worker = [&](const char *name) {
            Binding binding;
            auto ccode = openUnder(test, endpoint, binding, "key-a", "a-cfg", name);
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
        REQUIRE(std::get<2>(seen[0]) == "key-a");
        REQUIRE(std::get<2>(seen[1]) == "key-a");
        REQUIRE(global->globalKeys().size() == 1);
    }

    SECTION("a released key's idle IGlobal ends at once and the next open builds a new one") {
        Binding a;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a, "key-a", "a-cfg"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, a));
        REQUIRE(entries("end").empty());

        // No binding holds it: the release ends it now, no sweep needed
        releaseNow("key-a");
        auto ends = entries("end");
        REQUIRE(ends.size() == 1);
        REQUIRE(ends[0] == Record{"end", "", "a-cfg"});
        REQUIRE(global->globalKeys().empty());

        // A second release has nothing to end
        releaseNow("key-a");
        REQUIRE(entries("end").size() == 1);

        // The next open builds a fresh IGlobal: beginGlobal runs again
        Binding again;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, again, "key-a", "a-cfg-2"));
        auto begins = entries("begin");
        REQUIRE(begins.size() == 2);
        REQUIRE(begins[1] == Record{"begin", "", "a-cfg-2"});
        REQUIRE_NO_ERROR(closeUnder(endpoint, again));
    }

    SECTION("a held key's IGlobal ends at its last binding's release, not before") {
        Binding a1, a2;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a1, "key-a", "a-cfg", "a1.txt"));
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a2, "key-a", "a-cfg", "a2.txt"));

        // Two bindings hold it: the release only marks it
        releaseNow("key-a");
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
        REQUIRE_NO_ERROR(openUnder(test, endpoint, again, "key-a", "a-cfg-2"));
        REQUIRE(entries("begin").size() == 2);
        REQUIRE_NO_ERROR(closeUnder(endpoint, again));
        REQUIRE(entries("end").size() == 1);
        REQUIRE(global->globalKeys().size() == 1);
    }

    SECTION("a release ends only its key; an unknown key and the default slot are untouched") {
        Binding none, b;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, none, "", nullptr, "none.txt"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, none));
        REQUIRE_NO_ERROR(openUnder(test, endpoint, b, "key-b", "b-cfg", "b.txt"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, b));
        REQUIRE(global->globalKeys().size() == 2);

        // An unknown key does nothing
        releaseNow("key-unknown");
        REQUIRE(entries("end").empty());
        REQUIRE(global->globalKeys().size() == 2);

        // The empty key is the default slot's: never released
        releaseNow("");
        REQUIRE(entries("end").empty());
        REQUIRE(global->globalKeys().size() == 2);

        // The named key goes; the default slot stays
        releaseNow("key-b");
        auto ends = entries("end");
        REQUIRE(ends.size() == 1);
        REQUIRE(ends[0] == Record{"end", "", "b-cfg"});
        auto keys = global->globalKeys();
        REQUIRE(keys.size() == 1);
        REQUIRE(keys[0].empty());
    }

    SECTION("a released endGlobal that raises is logged to ops and the slot is erased anyway") {
        Binding a;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a, "key-a", "a-cfg"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, a));
        raiseOnEnd("a-cfg");

        auto &monitor = ::engine::config::monitor();
        const auto errorsBefore = monitor->errors().size();

        releaseNow("key-a");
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
            REQUIRE_NO_ERROR(openUnder(test, endpoint, a, "key-a", "a-cfg"));

            Error closed;
            async::Thread releaser{_location, "ctl-release",
                                   [] { releaseNow("key-a"); }};
            REQUIRE_NO_ERROR(releaser.start());
            closed = closeUnder(endpoint, a);
            REQUIRE_NO_ERROR(releaser.join());
            REQUIRE_NO_ERROR(closed);

            REQUIRE(entries("begin").size() == static_cast<size_t>(round + 1));
            REQUIRE(entries("end").size() == static_cast<size_t>(round + 1));
            REQUIRE(global->globalKeys().empty());
        }
    }

    SECTION("ending the endpoint ends every key's IGlobal") {
        Binding a, b;
        REQUIRE_NO_ERROR(openUnder(test, endpoint, a, "key-a", "a-cfg", "a.txt"));
        REQUIRE_NO_ERROR(openUnder(test, endpoint, b, "key-b", "b-cfg", "b.txt"));
        REQUIRE_NO_ERROR(closeUnder(endpoint, a));
        REQUIRE_NO_ERROR(closeUnder(endpoint, b));

        REQUIRE_NO_ERROR(test.disconnect());
        auto ends = entries("end");
        REQUIRE(ends.size() == 2);
    }

    // The global outlives the endpoint in a section that did not disconnect
    global.reset();
}
