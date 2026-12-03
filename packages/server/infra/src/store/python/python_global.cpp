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

#include <infra.h>

namespace rocketride::store::python_base {
//-------------------------------------------------------------------------
/// @details
///		The registry of live node globals the engine-wide sweep walks, and
///		the one sweep thread
//-------------------------------------------------------------------------
std::mutex IPythonGlobalBase::s_registryLock;
std::condition_variable IPythonGlobalBase::s_registryIdle;
std::set<IPythonGlobalBase *> IPythonGlobalBase::s_registry;
int IPythonGlobalBase::s_sweepsInside = 0;
std::condition_variable IPythonGlobalBase::s_sweepEnded;
std::optional<async::Thread> IPythonGlobalBase::s_sweeper;
std::atomic<uint64_t> IPythonGlobalBase::s_lastIncarnation{0};

//-------------------------------------------------------------------------
/// @details
///		The live caller-slot cap, which only a test lowers
//-------------------------------------------------------------------------
size_t g_maxCallerSlots = CONST_IGLOBAL_MAX_CALLER_SLOTS;

//-------------------------------------------------------------------------
/// @details
///		The sweep period, which only a test shortens
//-------------------------------------------------------------------------
std::atomic<std::chrono::milliseconds> g_sweepPeriod{
    std::chrono::seconds(CONST_IGLOBAL_SWEEP_SECONDS)};

//-------------------------------------------------------------------------
/// @details
///		Imports <path>.<name> from the node package. The file is optional:
///		an absent file returns an empty handle, while a file that fails
///		to import is an error.
///	@param[in]	path
///		The node package, e.g. nodes.store_qdrant
///	@param[in]	name
///		The submodule file name without extension, e.g. IGlobal
//-------------------------------------------------------------------------
static ErrorOr<py::object> loadOptionalSubmodule(const Text &path,
                                                 const char *name) noexcept {
    py::object pyModule;

    const auto python = localfcn()->Error {
        const Text moduleName = _ts(path, ".", name);

        // find_spec imports the parent package only, so an absent file costs
        // nothing more than the (empty) package __init__
        auto pyUtil = py::module_::import("importlib.util");
        if (pyUtil.attr("find_spec")(moduleName).is_none()) {
            auto sysModules = py::module_::import("sys").attr("modules");
            const auto pyPath = py::str(std::string(path));
            if (sysModules.contains(pyPath)) {
                py::object parent = sysModules[pyPath];
                if (!parent.is_none() && py::hasattr(parent, name))
                    return APERR(Ec::InvalidModule, name,
                                 "must be defined in its own submodule",
                                 moduleName,
                                 _ts("(", name, ".py), not in ", path,
                                     "/__init__.py"));
            }
            return {};
        }

        pyModule = py::module_::import(moduleName);
        return {};
    };

    if (auto ccode = callPython(python)) return ccode;

    return pyModule;
}

//-------------------------------------------------------------------------
/// @details
///		Constructor - resolves the node package and the class every
///		control's IGlobal is built from. The node package contract is
///		file-per-class: <path>.IGlobal is imported when the pipe runs
///		(falling back to rocketlib.IGlobalBase, so an instance's settings
///		resolve for a node that ships only IInstance.py), and in CONFIG /
///		PIPELINE_CONFIG mode only <path>.IValidator (falling back to
///		rocketlib.IValidatorBase) - IGlobal.py is never imported there.
///		No IGlobal object is constructed here: each control's is built on
///		the first binding that touches the node under it (acquireSlot)
//-------------------------------------------------------------------------
IPythonGlobalBase::IPythonGlobalBase(const FactoryArgs &args) noexcept
    : Parent(args) {
    // Define this so we can set a breakpoint if we need to
    auto python = localfcn()->Error {
        // Get our service definition
        auto service = IServices::getServiceDefinition(pipeType.logicalType);
        if (!service) return service.ccode();
        const auto &serviceDef = **service;

        // Determine the package to import from serviceDef.nodePath, if
        // specified, or from pipeType.logicalType - otherwise
        auto servicePath = serviceDef.nodePath
                               ? static_cast<TextView>(serviceDef.nodePath)
                               : static_cast<TextView>(pipeType.logicalType);
        m_modulePath = _ts(servicePath);

        // The factory kind config.node reports for every control, resolved
        // here while the service definition is visible
        if (serviceDef.physicalType)
            m_physicalType = _ts(static_cast<TextView>(serviceDef.physicalType));

        // Are we supporting our endpoint?
        if (endpoint->pipeType.logicalType == pipeType.logicalType &&
            endpoint->pipeType.physicalType == pipeType.physicalType) {
            // Since the log/phy names are the same, we know this is a python
            // endpoint
            auto &pythonEndpoint =
                static_cast<IPythonEndpointBase &>(*endpoint);

            // Yes we are, so use the endpoints python IEndpoint
            m_pyEndpoint = pythonEndpoint.m_pyEndpoint;
        } else {
            // Load our util module so we can setup a dummy IEndpoint
            Text utilName = "rocketlib";
            auto pyUtil = python::loadModule(utilName);
            if (!pyUtil) return pyUtil.ccode();

            // Get the module
            auto pyUtilModule = *pyUtil;

            // Check it
            if (!py::hasattr(pyUtilModule, "IEndpointBase"))
                return APERR(Ec::InvalidModule,
                             "The IEndpointBase template is missing");

            // Create the wrapper endpoint
            m_pyEndpoint = pyUtilModule.attr("IEndpointBase")();

            // Save the physical endpoint into the endpoint key
            m_pyEndpoint.attr("endpoint") =
                py::cast(static_cast<IServiceEndpoint *>(endpoint.get()));
        }

        // Config mode validates: import the validator, never the global
        const bool configMode = m_openMode == OPEN_MODE::CONFIG ||
                                m_openMode == OPEN_MODE::PIPELINE_CONFIG;
        const char *className = configMode ? "IValidator" : "IGlobal";

        // Import <path>.IGlobal / <path>.IValidator - both are optional
        auto pyModule = loadOptionalSubmodule(m_modulePath, className);
        if (!pyModule) return pyModule.ccode();
        m_pyModule = *pyModule;

        // The class every object is constructed from
        py::object pyClass;
        if (m_pyModule) {
            // The file is present, so the class is not optional
            if (!py::hasattr(m_pyModule, className))
                return APERR(Ec::InvalidModule, "Class", className,
                             "is missing from", _ts(m_modulePath, ".",
                                                    className));

            pyClass = m_pyModule.attr(className);
        } else {
            // No IValidator.py / IGlobal.py: the framework default. The
            // validator checks the configuration against the schema; the
            // global resolves it, so an instance's settings work for a
            // node that ships only IInstance.py
            const char *baseName =
                configMode ? "IValidatorBase" : "IGlobalBase";
            Text utilName = "rocketlib";
            auto pyUtil = rocketride::python::loadModule(utilName);
            if (!pyUtil) return pyUtil.ccode();

            if (!py::hasattr(*pyUtil, baseName))
                return APERR(Ec::InvalidModule, "The", baseName,
                             "template is missing");

            pyClass = pyUtil->attr(baseName);
        }

        if (configMode) {
            // No control exists in config mode: the one validator reads the
            // task file's configuration through the same glb an IGlobal does
            m_pyValidator = pyClass();
            m_pyValidator.attr("IEndpoint") = m_pyEndpoint;
            m_pyValidator.attr("glb") =
                py::cast(makeContext({}, pipeType.connConfig));

            // WHICH NODE this is. The validator's glb carries no control -
            // there is none in config mode - so without this a save-time
            // probe that asks for the node's credential names no node and
            // is refused, which the database nodes turn into a warning on
            // every save
            m_pyValidator.attr("_rr_node") = std::string(pipeType.id);
            return {};
        }

        // The IGlobal class: one object per control, built on first touch
        m_pyGlobalClass = pyClass;

        // Where this node's configuration sits in the open's config list:
        // the task file's component order, which is what the server wrote
        // and reads back (plan 5.3). Outside a pipeline (a filter stack
        // named by type) it is the stack position
        m_stackIndex = stackIndex();
        return {};
    };

    m_boundError = callPython(python);

    // Config mode has nothing to sweep; a pipe-mode node joins the sweep
    if (!m_boundError && m_pyGlobalClass) {
        std::lock_guard<std::mutex> guard(s_registryLock);

        s_registry.insert(this);

        // The first live global starts the one sweep thread. A thread
        // that did not start is not kept: the next global tries again,
        // and the ops stream hears why (>ERR)
        if (!s_sweeper) {
            s_sweeper.emplace(_location, "IGlobalSweep",
                              &IPythonGlobalBase::sweepProcess);
            if (auto ccode = s_sweeper->start()) {
                s_sweeper.reset();
                if (::rocketride::config::monitor())
                    ::rocketride::config::monitor()->error(APERR(
                        ccode, "The IGlobal sweep thread did not start"));
            }
        }
    }
}

//-------------------------------------------------------------------------
/// @details
///		Destructor - leaves the sweep (stopping the sweep thread with the
///		last global, outside the registry lock the thread itself takes)
///		and drops the Python handles under the GIL. The slots were ended
///		by endFilterGlobal; whatever is still here is released without
///		calling into the node
//-------------------------------------------------------------------------
IPythonGlobalBase::~IPythonGlobalBase() noexcept {
    // Leave the registry once no sweep holds us (a sweep that snapshotted
    // us may still be in our sweepIdle); take the thread with us when we
    // were the last
    std::optional<async::Thread> retire;
    _block() {
        std::unique_lock<std::mutex> guard(s_registryLock);

        s_registryIdle.wait(guard, [this] { return m_sweepHold == 0; });
        s_registry.erase(this);
        if (s_registry.empty()) {
            retire = std::move(s_sweeper);
            s_sweeper.reset();
        }
    }
    retire.reset();

    // Clean up python side
    _block() {
        rocketride::python::LockPython lock;

        _block() {
            std::lock_guard<std::mutex> guard(m_slotsLock);
            m_slots.clear();
        }
        m_pyValidator = {};
        m_pyGlobalClass = {};
        m_pyEndpoint = {};
        m_pyModule = {};
    }
}

//-------------------------------------------------------------------------
/// @details
///		This node's index in the task file's component list - the index
///		the open's `config` list is addressed by (plan 5.3; the component
///		order _build_task wrote). A node the component list does not
///		name (a filter a node inserted while it began) has no index: the
///		open's list carries nothing for it, so it runs on its own
///		connConfig rather than on another component's by position. A
///		stack built without a pipeline (a filter stack named by type)
///		uses the stack position
//-------------------------------------------------------------------------
std::optional<size_t> IPythonGlobalBase::stackIndex() noexcept {
    // Step 1: the pipeline's component order, when there is one
    auto &components = endpoint->config.pipeline.components();
    if (components.isArray()) {
        for (json::Value::ArrayIndex i = 0; i < components.size(); ++i)
            if (components[i].isObject() &&
                components[i].lookup<Text>("id", "") == pipeType.id)
                return i;
        return {};
    }

    // Step 2: otherwise the position in the endpoint's stack
    for (size_t i = 0; i < endpoint->pipeStack.size(); ++i)
        if (endpoint->pipeStack[i].id == pipeType.id) return i;

    return {};
}

//-------------------------------------------------------------------------
/// @details
///		The author's display name for this node: the task-file component
///		entry's `name`, else the component id (what the server labels a
///		node by). A stack built without a pipeline has only the id
//-------------------------------------------------------------------------
Text IPythonGlobalBase::componentName() noexcept {
    auto &components = endpoint->config.pipeline.components();
    if (components.isArray()) {
        for (json::Value::ArrayIndex i = 0; i < components.size(); ++i) {
            if (!components[i].isObject() ||
                components[i].lookup<Text>("id", "") != pipeType.id)
                continue;
            auto name = components[i].lookup<Text>("name", "");
            return name.empty() ? pipeType.id : name;
        }
    }
    return pipeType.id;
}

//-------------------------------------------------------------------------
/// @details
///		One slot's view of this node, as rocketlib reads it through glb:
///		the identity the reserved `config.node` record carries (plan
///		5.6.4) and an OWNED python copy of the configuration. controlId is
///		the control this slot's caller came through (see GlobalContext).
///		Nothing in it points into engine
///		memory, so a reference a node keeps past the idle sweep stays
///		valid. Called with the GIL held.
///
///		physicalType is the FACTORY the engine built the node with, the
///		service definition's `node` ("python" here), as config.node
///		documents it; the pipe stack's physicalType is the name the
///		node's factory is registered under (its provider), which is not
///		that
//-------------------------------------------------------------------------
GlobalContext IPythonGlobalBase::makeContext(const Text &controlId,
                                            const json::Value &connConfig) {
    // Step 1: the factory kind the constructor resolved, else the stack's own
    const Text &physicalType =
        m_physicalType ? m_physicalType : pipeType.physicalType;

    // Step 2: the record, every field an owned copy
    return GlobalContext{controlId,
                         pipeType.id,
                         componentName(),
                         pipeType.logicalType,
                         physicalType,
                         pipeType.capabilities,
                         rocketride::python::pyjson::jsonToDict(connConfig)};
}

//-------------------------------------------------------------------------
/// @details
///		Nothing per caller is begun with the endpoint: a caller's IGlobal
///		is built by that caller's first binding (acquireSlot)
//-------------------------------------------------------------------------
Error IPythonGlobalBase::beginFilterGlobal() noexcept {
    LOGPIPE();

    if (m_boundError) return m_boundError;

    return Parent::beginFilterGlobal();
};

//-------------------------------------------------------------------------
/// @details
///		Ends every IGlobal still on this node (endGlobal) and
///		releases the Python handles. A node whose endGlobal fails is
///		reported after every slot had its turn
//-------------------------------------------------------------------------
Error IPythonGlobalBase::endFilterGlobal() noexcept {
    LOGPIPE();

    if (m_boundError) return m_boundError;

    // Take every slot out of the map: nothing can find one from here on
    std::map<SlotKey, SlotPtr> slots;
    _block() {
        std::lock_guard<std::mutex> guard(m_slotsLock);
        slots.swap(m_slots);
    }

    // End them one by one, each under its own lock
    Error ccode;
    for (auto &[key, slot] : slots) {
        std::lock_guard<std::mutex> guard(slot->lock);

        // Only a slot that was announced as built is announced as ended
        const bool wasBuilt = slot->built.load();

        slot->retired = true;
        ccode = endSlot(*slot) || ccode;

        if (wasBuilt) announceSlot(*slot, "ended", "endpoint");
    }

    // Release the endpoint, the class and the module
    _block() {
        rocketride::python::LockPython lock;

        m_pyEndpoint = {};
        m_pyGlobalClass = {};
        m_pyValidator = {};
        m_pyModule = {};
    }

    return checkCallParent(ccode) ? Parent::endFilterGlobal() : ccode;
};

//-------------------------------------------------------------------------
/// @details
///		Config mode: run the node's IValidator over the task file's
///		configuration
//-------------------------------------------------------------------------
Error IPythonGlobalBase::validateConfig() noexcept {
    LOGPIPE();

    if (m_boundError) return m_boundError;

    const auto python = localfcn()->Error {
        // If we have an IValidator
        if (m_pyValidator) {
            if (py::hasattr(m_pyValidator, "validateConfig"))
                m_pyValidator.attr("validateConfig")();
        }
        return {};
    };

    auto ccode = callPython(python);

    return checkCallParent(ccode) ? Parent::validateConfig() : ccode;
}

//-------------------------------------------------------------------------
/// @details
///		Build one slot's IGlobal: construct it from the node's class,
///		inject IEndpoint and the glb (the identity and the configuration),
///		run beginGlobal(). Called with the GIL held and the slot locked.
///		A build that fails leaves no object behind
///	@param[in]	slot
///		The slot to build, keyed by its caller (slot.key.text())
///	@param[in]	controlId
///		What glb.controlId reads: this slot's control, and empty only for
///		the default slot, which no control drives
///	@param[in]	connConfig
///		The configuration the IGlobal is built from
//-------------------------------------------------------------------------
Error IPythonGlobalBase::buildSlot(GlobalSlot &slot, const Text &controlId,
                                   json::Value connConfig,
                                   const Text &binding) noexcept {
    // The config arrives as the pipeline stores it. A secret leaf used to
    // ride a `secureParameters` token that was opened here with the
    // deployment secret, so the node read plaintext; nothing seals or opens
    // one now, and a secret a pipeline holds it holds in plain sight - a
    // connection is how one stays out of a pipeline.
    //
    // Nothing is opened, checked or refused here either: a sealed block in
    // this config is ignored, as it is everywhere else now
    const auto python = localfcn()->Error {
        // Create the IGlobal of this slot
        slot.global = m_pyGlobalClass();

        // Initialize it with the host endpoint
        slot.global.attr("IEndpoint") = m_pyEndpoint;

        // The slot's view of the node: rocketlib resolves self.config from
        // glb.connConfig, the configuration as an owned copy
        slot.global.attr("glb") = py::cast(makeContext(controlId, connConfig));

        // WHO IS ASKING, for the length of beginGlobal only. A node asks for
        // its credential there (self.server.credentials(type)), and the
        // request has to name this node and the binding whose request is
        // building the slot - neither of which the IGlobal can know by
        // itself, and neither of which may come from node code.
        //
        // Cleared again below, so a credential asked for later - from a
        // helper, from a thread the node kept - finds no binding to borrow
        // rather than borrowing one that has ended
        slot.global.attr("_rr_node") = std::string(pipeType.id);
        slot.global.attr("_rr_binding") = binding.empty()
                                              ? py::object(py::none())
                                              : py::object(py::str(binding));

        // The build is over the moment beginGlobal leaves, however it
        // leaves: the binding that built the slot is no longer the one any
        // later call would be for. A guard rather than a line after the
        // call, because beginGlobal can RAISE - and a node that started a
        // helper holding self before raising would otherwise leave the dead
        // build's binding on an object that outlives the build, so the
        // helper's next credential request would name a request that has
        // ended instead of naming none. The clear cannot be allowed to
        // throw out of a destructor that may run while an exception is
        // already on its way
        util::Guard clearBinding{[] {}, [&slot] {
            try {
                slot.global.attr("_rr_binding") = py::none();
            } catch (...) {
                // The object is going anyway; nothing here is recoverable
            }
        }};

        // Begin it
        if (py::hasattr(slot.global, "beginGlobal")) {
            LifecycleScope lifecycle;
            slot.global.attr("beginGlobal")();
        }
        return {};
    };

    if (auto ccode = callPython(python)) {
        slot.global = {};
        return ccode;
    }

    slot.built = true;
    slot.incarnation = ++s_lastIncarnation;
    LOG(Python, "Built the IGlobal", slot.key.text(), "on", pipeType.id);

    // The server hears of it now. A release that marked the slot while it
    // was still being built found nothing to announce then (releaseKey), so
    // the mark is announced here: the slot ends with the binding building it
    announceSlot(slot, "built");
    if (slot.released.load()) announceSlot(slot, "releasing");
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Tell the server what became of one slot of this node: a `>GLB`
///		monitor line carrying the slot's key (control, org, user and the
///		configuration's fingerprint), its incarnation, this node and its
///		stack index. The server keeps its picture of the engine's IGlobals
///		from these lines alone, so it never has to ask: a slot is announced
///		when it is built, when a release marks it while a binding still
///		holds it, and when it ends, with what ended it. The incarnation
///		tells a slot from a newer one of the same key built while it was
///		still held, so the old one's end never ends the new one's record.
///
///		The line is the ENGINE's to write and never a node's (monitorOther
///		refuses the tag), and it names controls, so the server reads it for
///		itself and forwards it to no client. Only an app monitor's lines
///		reach a server; any other monitor would print the line as text
///	@param[in]	slot
///		The slot, locked by the caller; its key is all-empty for the
///		default slot
///	@param[in]	action
///		"built", "releasing" or "ended"
///	@param[in]	why
///		For "ended": "idle", "released", "capped" or "endpoint"
//-------------------------------------------------------------------------
void IPythonGlobalBase::announceSlot(const GlobalSlot &slot,
                                     const char *action,
                                     const char *why) noexcept {
    auto &monitor = ::rocketride::config::monitor();
    if (!monitor || !monitor->isAppMonitor()) return;

    const SlotKey &key = slot.key;
    json::Value payload(json::objectValue);
    payload["action"] = json::Value(std::string(action));
    if (why) payload["reason"] = json::Value(std::string(why));
    payload["controlId"] = json::Value(std::string(key.controlId));
    payload["orgId"] = json::Value(std::string(key.orgId));
    payload["userId"] = json::Value(std::string(key.userId));
    payload["globalKey"] = json::Value(std::string(key.fingerprint));
    payload["incarnation"] =
        json::Value(static_cast<json::UInt64>(slot.incarnation));
    payload["node"] = json::Value(std::string(pipeType.id));
    if (m_stackIndex)
        payload["stackIndex"] =
            json::Value(static_cast<json::UInt>(*m_stackIndex));

    monitor->other("GLB", payload.stringify(false));
}

//-------------------------------------------------------------------------
/// @details
///		End one slot's IGlobal: endGlobal() when it was begun, then the
///		object is dropped under the GIL. Called with the slot locked
//-------------------------------------------------------------------------
Error IPythonGlobalBase::endSlot(GlobalSlot &slot) noexcept {
    Error ccode;

    if (slot.built) {
        const auto python = localfcn()->Error {
            if (py::hasattr(slot.global, "endGlobal")) {
                LifecycleScope lifecycle;
                slot.global.attr("endGlobal")();
            }
            return {};
        };

        ccode = callPython(python);
    }

    // The object goes whether or not endGlobal succeeded
    _block() {
        rocketride::python::LockPython lock;

        slot.global = {};
    }
    slot.built = false;

    return ccode;
}

//-------------------------------------------------------------------------
/// @details
///		Bind a binding to its CALLER's IGlobal, building it on that
///		caller's first touch (plan 4.1 rules 1-2)
//-------------------------------------------------------------------------
ErrorOr<IPythonGlobalBase::SlotPtr> IPythonGlobalBase::acquireSlot(
    const SlotKey &key, const py::object &carried,
    const Text &binding) noexcept {
    if (m_boundError) return m_boundError;

    if (!m_pyGlobalClass)
        return APERR(Ec::InvalidCommand, "No IGlobal is built in config mode",
                     pipeType.id);

    // Step 1: the configuration this binding's frame carried for this node.
    // The KEY is not read here: the engine captured it when it set the
    // caller, because this dict is the object node code holds as
    // self.caller, and a node that changed a field in it would otherwise
    // change which slot the nodes below it in the pipe bind to
    std::optional<json::Value> config;
    const auto readCaller = localfcn()->Error {
        if (!carried || !m_stackIndex || !py::isinstance<py::list>(carried))
            return {};

        const py::list list = py::reinterpret_borrow<py::list>(carried);
        if (*m_stackIndex < list.size()
            && py::isinstance<py::dict>(list[*m_stackIndex]))
            config = rocketride::python::pyjson::dictToJson(
                list[*m_stackIndex].cast<py::dict>());
        return {};
    };
    if (auto ccode = callPython(readCaller)) return ccode;

    // Over the cap, the control's least recently touched idle slot goes, so
    // this caller has room; done before the claim, and never to a slot a
    // binding holds nor to the one this binding is about to use
    if (!key.controlId.empty()) capCallerSlots(key);

    const Text contextControlId = key.controlId;

    // Step 2: find or create the slot and claim it. The wait releases the
    // GIL, so the binding that is building it can run Python meanwhile; a
    // slot the sweep or a release retired while we waited sends us back for
    // a new one. A new slot knows its key: a retire that starts from the
    // slot (its last binding's release) erases it by that key
    for (;;) {
        SlotPtr slot;
        _block() {
            std::lock_guard<std::mutex> guard(m_slotsLock);
            auto &entry = m_slots[key];
            if (!entry) {
                entry = std::make_shared<GlobalSlot>();
                entry->key = key;
            }
            slot = entry;
        }

        // The guard unlocks through the slot itself, never through the
        // handle: `return slot` moves the handle out before the guard runs
        GlobalSlot &held = *slot;
        _block() {
            rocketride::python::UnlockPython unlock;
            held.lock.lock();
        }
        util::Guard unlockSlot{[] {}, [&held] { held.lock.unlock(); }};

        if (slot->retired) continue;

        // A RELEASED SLOT IS NOT JOINED. The server releases a control's
        // slots when its configuration changed, and a release can only MARK
        // one a binding still std::holds_alternative (releaseGlobals, GlobalSlot::released):
        // it is retired by whichever binding lets go of it last. Until then
        // the slot was still this key's entry in the map, so a claim arriving
        // in that window joined it and ran on the configuration the slot was
        // built from - the connection as it was BEFORE the change.
        //
        // So the released slot stops being the entry, while staying alive for
        // the bindings that hold it: erase it (if it is still the entry) and
        // go round again, which creates a fresh slot under the same key. The
        // released one ends exactly as before, by its last binding's release.
        // The erase is what makes this terminate - a bare `continue` would
        // find the same entry for ever
        if (slot->released.load()) {
            std::lock_guard<std::mutex> guard(m_slotsLock);
            if (auto it = m_slots.find(key);
                it != m_slots.end() && it->second == slot)
                m_slots.erase(it);
            continue;
        }

        // Step 3: the first touch builds it
        if (!slot->built) {
            // The configuration this slot is built from is the one THIS
            // FRAME carried, and its fingerprint is part of the key, so a
            // slot built from one configuration can never serve a request
            // carrying another. The default slot (no caller) and a node the
            // open's list does not address (no stack index) run on the
            // node's own connConfig
            const bool defaultSlot = key.controlId.empty();
            json::Value connConfig;
            if (config)
                connConfig = std::move(*config);
            else if (defaultSlot || !m_stackIndex)
                connConfig = pipeType.connConfig;

            Error ccode;
            if (!config && !defaultSlot && m_stackIndex)
                ccode = APERR(Ec::InvalidCommand, "No configuration for IGlobal",
                              key.text(), "on node", pipeType.id,
                              "- no frame of this control has carried one to "
                              "this engine");
            else
                ccode = buildSlot(*slot, contextControlId, std::move(connConfig),
                                  binding);

            // A build that failed is not a slot: the next open tries again
            if (ccode) {
                slot->retired = true;
                std::lock_guard<std::mutex> guard(m_slotsLock);
                if (auto it = m_slots.find(key);
                    it != m_slots.end() && it->second == slot)
                    m_slots.erase(it);
                return ccode;
            }
        }

        // Step 4: the binding holds the slot from here to releaseSlot
        ++slot->bindings;
        slot->lastTouch = Clock::now();
        return slot;
    }
}

//-------------------------------------------------------------------------
/// @details
///		Release a binding's hold and touch the slot. The last binding to
///		let go of a released slot (releaseGlobals) ends it through the
///		retire protocol, on this thread. Called with the GIL held: the slot
///		lock is taken with the GIL released, the order every claim keeps
///		(acquireSlot)
///	@param[in,out]	slot
///		The binding's hold; empty on return
//-------------------------------------------------------------------------
void IPythonGlobalBase::releaseSlot(SlotPtr &slot) noexcept {
    if (!slot) return;

    // Step 1: touch it and drop this binding's hold. The decrement and the
    // read of `released` after it are sequentially consistent, so a release
    // racing this one sees either the binding gone or the mark read
    slot->lastTouch = Clock::now();
    const bool last = --slot->bindings == 0;

    // Step 2: the last hold on a released slot ends it. The slot is
    // re-checked under its lock: one retired meanwhile (the sweep, the
    // release itself) is gone already, and a binding that claimed it
    // meanwhile keeps it and ends it at its own release
    if (last && slot->released.load()) {
        GlobalSlot &held = *slot;
        _block() {
            rocketride::python::UnlockPython unlock;
            held.lock.lock();
        }
        std::lock_guard<std::mutex> guard(held.lock, std::adopt_lock);

        if (!held.retired && held.built.load() && held.bindings.load() == 0)
            retireSlot(slot, "released");
    }

    // Step 3: the binding no longer holds it; the slot lock was let go
    // above, before this handle can be the last one
    slot.reset();
}

//-------------------------------------------------------------------------
/// @details
///		The keys of the IGlobals built on this node: one per caller
///		(control, org, user), and the all-empty key of the default slot
//-------------------------------------------------------------------------
std::vector<SlotKey> IPythonGlobalBase::globalKeys() noexcept {
    std::vector<SlotKey> keys;

    std::lock_guard<std::mutex> guard(m_slotsLock);
    for (auto &[key, slot] : m_slots)
        if (slot->built.load()) keys.push_back(key);
    return keys;
}

//-------------------------------------------------------------------------
/// @details
///		The retire protocol, with the slot locked by the caller: the slot
///		is marked retired, its IGlobal is ended (endGlobal) and only then
///		is it taken out of the map. A binding arriving meanwhile waits on
///		the slot lock (GIL released), wakes on the retired slot and builds
///		a fresh one only after the old global released what it held, so
///		two IGlobals of one key never overlap on an exclusive resource. An
///		endGlobal that fails is the ops stream's to know (>ERR); the slot
///		is gone either way
///	@param[in]	slot
///		The slot to retire, locked by the caller
///	@param[in]	why
///		What ended it, for the log ("idle", "released")
//-------------------------------------------------------------------------
void IPythonGlobalBase::retireSlot(const SlotPtr &slot,
                                   const char *why) noexcept {
    // Step 1: retired first: a waiter that wakes on it goes back to the map
    slot->retired = true;

    // Step 2: end it; a failed endGlobal is reported, and the slot goes
    // either way
    if (auto ccode = endSlot(*slot); ccode && ::rocketride::config::monitor())
        ::rocketride::config::monitor()->error(std::move(ccode));

    // Step 3: out of the map only now, with the old global ended; the key
    // is erased only while it still names this slot
    _block() {
        std::lock_guard<std::mutex> mapGuard(m_slotsLock);
        if (auto it = m_slots.find(slot->key);
            it != m_slots.end() && it->second == slot)
            m_slots.erase(it);
    }

    LOG(Python, "Ended the", why, "IGlobal", slot->key.text(), "on", pipeType.id);

    // Step 4: the server hears of it, with what ended it
    announceSlot(*slot, "ended", why);
}

//-------------------------------------------------------------------------
/// @details
///		End and erase every slot of this node idle since `before` with no
///		open binding. The candidates are picked under the map lock (the
///		atomics only), then each is re-checked under its own lock: a
///		binding that claimed it meanwhile keeps it. Each still idle goes
///		through the retire protocol (retireSlot)
//-------------------------------------------------------------------------
void IPythonGlobalBase::sweepIdle(Clock::time_point before) noexcept {
    // Step 1: the idle candidates
    std::vector<SlotPtr> candidates;
    _block() {
        std::lock_guard<std::mutex> guard(m_slotsLock);
        for (auto &[key, slot] : m_slots)
            if (slot->built.load() && slot->bindings.load() == 0 &&
                slot->lastTouch.load() < before)
                candidates.push_back(slot);
    }

    // Step 2: end each one that is still idle. A sweep thread asked to stop
    // goes on to no further slot
    for (auto &slot : candidates) {
        if (async::cancelled())
            return;

        std::lock_guard<std::mutex> guard(slot->lock);

        if (slot->retired || !slot->built.load() ||
            slot->bindings.load() != 0 || slot->lastTouch.load() >= before)
            continue;

        retireSlot(slot, "idle");
    }
}

//-------------------------------------------------------------------------
/// @details
///		Release a control's IGlobals on this node, every caller's. Each slot is
///		marked released first and then re-checked under its own lock: with
///		no binding holding it, it is retired now; with bindings, the last
///		one to let go retires it (releaseSlot). A binding that claims the
///		slot after the mark joins it and keeps it until it lets go, so two
///		IGlobals of one key never overlap. A slot still being built is
///		claimed by its builder as soon as the build is done, and ends with
///		that binding. Called without the GIL
///	@param[in]	controlId
///		The control whose slots are released - EVERY caller's - never the
///		default slot
//-------------------------------------------------------------------------
void IPythonGlobalBase::releaseKey(const Text &controlId,
                                   const Text &globalKey) noexcept {
    // Step 1: the slots of this control on this node. The control sorts
    // FIRST in the key, so its slots are a contiguous range: one walk from
    // its first key, with no scan of other controls' slots and no second
    // index to keep in step.
    //
    // ONE CONFIGURATION, WHEN THE SERVER NAMES IT. A release that follows a
    // configuration change carries the fingerprint it is retiring (the
    // server's `globalKey`), and only slots built from THAT configuration
    // are released: a caller whose configuration did not change keeps its
    // IGlobal instead of paying for a rebuild, which is what every
    // fingerprint of the control going at once used to cost. A release with
    // no globalKey still means every slot of the control - a control leaving
    // the registry and a dropped hold send none, and an older server sends
    // none at all
    std::vector<SlotPtr> slots;
    _block() {
        std::lock_guard<std::mutex> guard(m_slotsLock);
        for (auto it = m_slots.lower_bound(SlotKey{controlId, {}, {}});
             it != m_slots.end() && it->first.controlId == controlId; ++it) {
            if (!globalKey.empty() && it->first.fingerprint != globalKey)
                continue;
            slots.push_back(it->second);
        }
    }
    if (slots.empty()) return;

    for (auto &slot : slots) {
        // Step 2: mark it before reading the bindings, so the binding that
        // holds it last sees the mark (see GlobalSlot::released)
        slot->released = true;

        // Step 3: no binding holds it: end it now, under its lock, unless
        // the sweep or the endpoint retired it first. The lock is taken
        // without the GIL, as the sweep takes it
        std::lock_guard<std::mutex> guard(slot->lock);
        if (slot->retired || !slot->built.load()) continue;

        // A binding still holds it: it ends at that binding's release, and
        // the server hears now that it is on its way out
        if (slot->bindings.load() != 0) {
            announceSlot(*slot, "releasing");
            continue;
        }

        // Step 4: the retire protocol ends and erases it
        retireSlot(slot, "released");
    }
}

//-------------------------------------------------------------------------
/// @details
///		Make room for one more caller of this control, where it already
///		holds the cap (CONST_IGLOBAL_MAX_CALLER_SLOTS, which a test may
///		lower through g_maxCallerSlots): the least recently touched
///		IDLE slot of that control is ended (endGlobal) and erased.
///
///		An IGlobal belongs to ONE CALLER, so a control with many users
///		holds callers x nodes of them, each able to hold connections,
///		clients and a credential. The idle sweep gives them back in its
///		own time; this is the bound that does not wait for it.
///
///		A slot a binding holds is NEVER taken - it is someone's live
///		request - so with every slot of the control busy nothing is
///		retired and the new slot is created OVER the cap. Honest work is
///		never REFUSED: the cap is soft, and
///		CONST_IGLOBAL_MAX_CALLER_SLOTS states what it does and does not
///		promise. It does cost the arriving caller the victim's endGlobal,
///		which runs on this thread; what it never costs is a wait on a
///		teardown another thread is already running, because the victim's
///		lock is taken with try_lock and a held one gives up the eviction.
///
///		NOR IS THE SLOT THIS BINDING IS ABOUT TO USE. A caller whose slot
///		already exists makes no more room needed, so nothing is retired
///		for it at all: without that, a control sitting at the cap would
///		end the least recently used idle slot on every request - which can
///		be the returning caller's own - and rebuild it a moment later,
///		turning a cap into a teardown on every call.
///		Called with the GIL held; the slot lock is taken without it
///	@param[in]	wanted
///		The key this binding is about to claim: it is never the victim,
///		and a key already in the map needs no room
//-------------------------------------------------------------------------
void IPythonGlobalBase::capCallerSlots(const SlotKey &wanted) noexcept {
    const Text &controlId = wanted.controlId;

    // Step 1: the control's slots, and the idlest of them that is not the
    // one we are here to use. Counted and chosen in one pass under the map
    // lock, reading only the atomics. A key already there needs no room
    SlotPtr oldest;
    size_t held = 0;
    _block() {
        std::lock_guard<std::mutex> guard(m_slotsLock);
        if (m_slots.count(wanted)) return;

        for (auto it = m_slots.lower_bound(SlotKey{controlId, {}, {}});
             it != m_slots.end() && it->first.controlId == controlId; ++it) {
            ++held;
            auto &slot = it->second;
            if (!slot->built.load() || slot->bindings.load() != 0) continue;
            if (!oldest || slot->lastTouch.load() < oldest->lastTouch.load())
                oldest = slot;
        }
    }
    if (held < g_maxCallerSlots || !oldest) return;

    // Step 2: end it, unless a binding claimed it, or used it, while we
    // chose. The lock is taken with the GIL released, the order every claim
    // keeps. lastTouch is re-read as well as bindings: a slot that served a
    // request and released it between the choice and this lock is now the
    // MOST recent, and evicting it would throw away the warmest slot
    const auto chosenTouch = oldest->lastTouch.load();
    _block() {
        GlobalSlot &slot = *oldest;

        // NEVER WAIT for the victim. A held lock means another thread is
        // already ending or claiming it, and blocking here would make an
        // arriving caller wait out a stranger's endGlobal - which can be a
        // model teardown of minutes - for room it is going to get anyway.
        // The cap is soft: give up the eviction and let the count go over,
        // as it already does for a control whose every slot is busy
        std::unique_lock<std::mutex> guard(slot.lock, std::try_to_lock);
        if (!guard.owns_lock()) return;

        if (slot.retired || !slot.built.load() || slot.bindings.load() != 0
            || slot.lastTouch.load() != chosenTouch)
            return;

        // The node's endGlobal runs here, on the thread of ANOTHER caller's
        // request. It must not run under that caller's binding: anything it
        // does that names the current binding - an egress request, a
        // credential fetch - would name the wrong one, and the wrong caller
        // would be billed for it. An empty scope makes it engine-level work
        // for its duration, which is what a teardown is
        rocketride::egress::BindingScope engineLevel{rocketride::egress::SharedBinding{}};
        retireSlot(oldest, "capped");
    }

    LOG(Always, "The IGlobals of the control", controlId, "on node",
        pipeType.id, "passed the soft cap of", g_maxCallerSlots,
        "callers; the least recently used idle one was ended to make room");
}

//-------------------------------------------------------------------------
/// @details
///		Visit every live node global, outside the registry lock. The lock
///		covers the snapshot only: each global is pinned (m_sweepHold)
///		while it is visited, so its destructor waits for the visit instead
///		of the visit holding a lock across a node's endGlobal - which may
///		itself construct or destroy a global (validatePipeline from
///		Python) and would block on the same, non-recursive, lock. The idle
///		sweep and a release both walk the globals this way
///	@param[in]	visit
///		Called once per global, with no lock held
//-------------------------------------------------------------------------
void IPythonGlobalBase::forEachGlobal(
    const std::function<void(IPythonGlobalBase &)> &visit) noexcept {
    // Step 1: pin every live global
    std::vector<IPythonGlobalBase *> globals;
    _block() {
        std::lock_guard<std::mutex> guard(s_registryLock);
        globals.reserve(s_registry.size());
        for (auto *global : s_registry) {
            ++global->m_sweepHold;
            globals.push_back(global);
        }
    }

    // Step 2: visit each outside the registry lock, then let it go and
    // wake a destructor waiting for it
    for (auto *global : globals) {
        visit(*global);

        _block() {
            std::lock_guard<std::mutex> guard(s_registryLock);
            --global->m_sweepHold;
        }
        s_registryIdle.notify_all();
    }
}

//-------------------------------------------------------------------------
/// @details
///		The engine-wide sweep over every live node global (forEachGlobal)
//-------------------------------------------------------------------------
void IPythonGlobalBase::sweepIdleGlobals(std::chrono::seconds idle) noexcept {
    // Step 1: a slot last touched before this is idle
    const auto before = Clock::now() - idle;

    // Step 2: sweep every node global, each pinned while it is swept
    forEachGlobal(
        [before](IPythonGlobalBase &node) { node.sweepIdle(before); });
}

//-------------------------------------------------------------------------
/// @details
///		Release a CONTROL's IGlobals - every caller's - on every live node
///		global (forEachGlobal): the walk, the pins and the locks are the
///		sweep's, so a release never races the sweep, a build or a global's
///		destructor
//-------------------------------------------------------------------------
void IPythonGlobalBase::releaseGlobals(const Text &controlId,
                                       const Text &globalKey) noexcept {
    // Step 1: the default slot belongs to the task, never to a control
    if (controlId.empty()) return;

    // Step 2: release the control's slots on every node global, each pinned
    // while it is visited
    forEachGlobal([&controlId, &globalKey](IPythonGlobalBase &node) {
        node.releaseKey(controlId, globalKey);
    });

    if (globalKey.empty())
        LOG(Python, "Released the IGlobals of the control", controlId);
    else
        LOG(Python, "Released the IGlobals of the control", controlId,
            "built from the configuration", globalKey);
}

//-------------------------------------------------------------------------
/// @details
///		Stop the sweep thread, waiting at most `wait` for a sweep that is
///		inside a node's endGlobal
//-------------------------------------------------------------------------
bool IPythonGlobalBase::stopSweep(std::chrono::milliseconds wait) noexcept {
    // Step 1: ask it to stop and wait until it is out. async::Thread has no
    // timed join, so the thread is taken for the join only once it has left:
    // that join is short. Asked again on each wake: a global built meanwhile
    // may have started another thread
    std::optional<async::Thread> retire;
    bool ended = false;
    _block() {
        std::unique_lock<std::mutex> guard(s_registryLock);

        ended = s_sweepEnded.wait_for(guard, wait, [] {
            if (s_sweeper) s_sweeper->cancel();
            return s_sweepsInside == 0;
        });
        if (ended) {
            retire = _mv(s_sweeper);
            s_sweeper.reset();
        }
    }

    if (!ended) {
        LOG(Always, "The IGlobal sweep did not end within", wait.count(),
            "ms; a node's endGlobal may be hanging");
        return false;
    }
    if (!retire)
        return true;

    // Step 2: join it outside the registry lock, which it takes itself
    retire.reset();
    LOG(Python, "The IGlobal sweep thread is stopped");
    return true;
}

//-------------------------------------------------------------------------
/// @details
///		The sweep thread: every CONST_IGLOBAL_SWEEP_SECONDS (which a test may
///		shorten through g_sweepPeriod), end the controls idle longer than
///		CONST_IGLOBAL_IDLE_SECONDS
//-------------------------------------------------------------------------
void IPythonGlobalBase::sweepProcess() noexcept {
    // Counted from here until the return, for stopSweep
    _block() {
        std::lock_guard<std::mutex> guard(s_registryLock);
        ++s_sweepsInside;
    }
    util::Guard leave{[] {
        _block() {
            std::lock_guard<std::mutex> guard(s_registryLock);
            --s_sweepsInside;
        }
        s_sweepEnded.notify_all();
    }};

    while (!async::cancelled()) {
        // Sleep the period in short steps so a stop is prompt
        for (std::chrono::milliseconds slept{0}; slept < g_sweepPeriod.load();
             slept += 100ms) {
            if (async::cancelled()) return;
            async::sleep(100ms);
        }

        sweepIdleGlobals(std::chrono::seconds(CONST_IGLOBAL_IDLE_SECONDS));
    }
}

}  // namespace rocketride::store::python_base
