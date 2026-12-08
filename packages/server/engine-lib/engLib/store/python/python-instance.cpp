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

#include <engLib/eng.h>

namespace engine::store::pythonBase {
//-------------------------------------------------------------------------
/// @details
///		Constructor - creates underlying python objects and binds them
///		to the handles.
//-------------------------------------------------------------------------
IPythonInstanceBase::IPythonInstanceBase(const FactoryArgs &args) noexcept
    : Parent(args),
      m_global((static_cast<IPythonGlobalBase &>(*args.global))),
      m_endpoint((static_cast<IPythonEndpointBase &>(*args.endpoint))) {
    // Setup the instance filter
    const auto python = localfcn()->Error {
        // Load the rocketlib module
        py::object pyRocketRide = python::loadModule("rocketlib");

        // Get the base class - this will throw if not there
        py::object pyBaseClass = pyRocketRide.attr("IInstanceBase");

        // Import the node's <path>.IInstance submodule and get the class -
        // both will throw if not there. The CLASS is kept: an instance is
        // constructed per binding, on the first touch (beginBinding)
        const Text moduleName = _ts(m_global.m_modulePath, ".IInstance");
        py::object pyInstanceModule = python::loadModule(moduleName);
        py::object pyInstanceClass = pyInstanceModule.attr("IInstance");
        m_pyInstanceClass = pyInstanceClass;

        // Determine if a function is supported or not - probed on the
        // class once, never per instance
        auto bindMethod =
            localfcn(PythonMethod pyMethod, const char *pyMethodName) {
            // If this doesn't have it at all, it is not bound - happens if the
            // function is not defined in the IInstance class and it is not
            // derived from IInstanceBase
            if (!py::hasattr(pyInstanceClass, pyMethodName)) return;

            // If it isn't in the base class then someone forgot to update
            // the defintion in rocketride python interface
            if (!py::hasattr(pyBaseClass, pyMethodName)) {
                LOG(DebugOut, "Method", pyMethodName,
                    "was not found in IInstanceBase. Update rocketlib "
                    "interface module.");
                m_pyMethods |= pyMethod;
                return;
            }

            // Get the method from the base class
            const auto pyBaseClassMethod = pyBaseClass.attr(pyMethodName);

            // Get the method from the instance class - not our instatiation
            // of the instance class
            const auto pyInstanceClassMethod =
                pyInstanceClass.attr(pyMethodName);

            // If it is getting the method from the base class, not bound
            if (pyInstanceClassMethod.is(pyBaseClassMethod)) return;

            // It is bound, so enable it
            m_pyMethods |= pyMethod;
        };

        bindMethod(PythonMethod::BeginInstance, "beginInstance");
        bindMethod(PythonMethod::EndInstance, "endInstance");
        bindMethod(PythonMethod::CheckChanged, "checkChanged");
        bindMethod(PythonMethod::Control, "control");
        bindMethod(PythonMethod::Open, "open");
        bindMethod(PythonMethod::Flush, "flush");
        bindMethod(PythonMethod::Closing, "closing");
        bindMethod(PythonMethod::Close, "close");

        // The flush pass calls ONE hook: `flush`, or `closing`, its older
        // name, kept so nodes not yet renamed (and nodes outside this
        // repo) still flush. Each name counts as defined only when the
        // node's class overrides rocketlib's base, which defines both. A
        // node that defines both is flushed through `flush` alone, never
        // both, and the log says so once per node, not once per pipe
        if ((m_pyMethods & PythonMethod::Flush) &&
            (m_pyMethods & PythonMethod::Closing)) {
            m_pyMethods = m_pyMethods & ~PythonMethod::Closing;
            if (!m_global.m_flushAndClosingLogged.exchange(true))
                LOG(Always, "WARNING: node", m_global.m_modulePath,
                    "defines both flush and closing; the engine calls "
                    "flush only. Rename closing to flush");
        }

        bindMethod(PythonMethod::WriteTag, "writeTag");
        bindMethod(PythonMethod::WriteText, "writeText");
        bindMethod(PythonMethod::WriteTable, "writeTable");
        bindMethod(PythonMethod::WriteWords, "writeWords");
        bindMethod(PythonMethod::WriteJson, "writeJson");
        bindMethod(PythonMethod::WriteAudio, "writeAudio");
        bindMethod(PythonMethod::WriteVideo, "writeVideo");
        bindMethod(PythonMethod::WriteImage, "writeImage");
        bindMethod(PythonMethod::WriteQuestions, "writeQuestions");
        bindMethod(PythonMethod::WriteAnswers, "writeAnswers");
        bindMethod(PythonMethod::WriteClassifications, "writeClassifications");
        bindMethod(PythonMethod::WriteClassificationContext,
                   "writeClassificationContext");
        bindMethod(PythonMethod::WriteDocuments, "writeDocuments");

        bindMethod(PythonMethod::GetPermissions, "getPermissions");
        bindMethod(PythonMethod::GetPermissionsBulk, "getPermissionsBulk");
        bindMethod(PythonMethod::OutputPermissions, "outputPermissions");

        bindMethod(PythonMethod::GetThreadCount, "getThreadCount");

        return {};
    };

    m_boundError = callPython(python);
}

//-------------------------------------------------------------------------
/// @details
///		Destructor - makes sure we safely remove ptrs under the GIL
//-------------------------------------------------------------------------
IPythonInstanceBase::~IPythonInstanceBase() {
    _block() {
        engine::python::LockPython lock;

        m_pyInstance = {};
        m_pyInstanceClass = {};
        m_global.releaseSlot(m_slot);
    }
}

//-------------------------------------------------------------------------
/// @details
///		The node's IInstance for the current binding. The first call under
///		a binding constructs it (bindToGeneration -> beginBinding); later
///		calls return the same object until putPipe() ends the binding.
///		Called with the GIL held, from inside a callPython lambda or a
///		pybind getter: a bind failure is thrown as the Error it is
//-------------------------------------------------------------------------
py::object &IPythonInstanceBase::boundInstance() {
    if (m_boundError) throw m_boundError;

    if (auto ccode = bindToGeneration()) throw ccode;

    if (!m_pyInstance)
        throw APERR(Ec::InvalidCommand, "The node instance is not bound",
                    pipeType.id);

    return m_pyInstance;
}

//-------------------------------------------------------------------------
/// @details
///		Per-binding constructor (plan 4.1 rule 2). Builds the node's
///		IInstance and sets up the following on it
///
///			IEndpoint		contains an object of the users IEndpoint class
///			IGlobal			the users IGlobal object of the binding's
///							CALLER (its control, org and user, and the
///							fingerprint of the configuration its frame
///							carried), built by the global on that
///							caller's first touch
///			instance		this IPythonInstanceBase class which allows
///							access to instance functions, through a
///							handle held to this binding (R325)
///			_caller			the binding's caller context from the pipe,
///							when the opener set one
///
///			endpoint		<deprecated> - use IEndpoint.endpoint
///
///		then calls beginInstance() when the node defines it. The caller
///		context is in place before the node's first line of code runs
//-------------------------------------------------------------------------
Error IPythonInstanceBase::beginBinding() noexcept {
    LOGPIPE();

    if (m_boundError) return m_boundError;

    const auto python = localfcn()->Error {
        // This binding's CALLER's IGlobal (plan 4.1 rule 1): built by the
        // global on that caller's first touch of the node, from the
        // configuration this frame carried, and held until endBinding
        // While it is built (a model load, perhaps minutes) another builder
        // waiting on this node is never timed out (third round, item 1)
        m_buildingGlobal.store(true);
        // The key the engine captured when it set this binding's caller,
        // never the dict node code can reach
        SlotKey key;
        py::object carried;
        if (pipe) {
            const auto &captured = pipe->callerKey();
            key = SlotKey{captured.controlId, captured.orgId, captured.userId,
                          captured.fingerprint};
            carried = captured.config;
        }
        // And the binding goes with it: a node asking for its credential in
        // beginGlobal is asking for the request that is BUILDING the slot.
        // Read ONCE into a local: putPipe clears the binding before it waits
        // for the calls already admitted, so a build running on another
        // thread can see it present on the test and gone on the read, and
        // the dereference would be of a null shared_ptr
        const auto held = pipe ? pipe->binding() : nullptr;
        auto slot = m_global.acquireSlot(key, carried, held ? *held : Text{});
        m_buildingGlobal.store(false);
        if (!slot) return slot.ccode();
        m_slot = _mv(*slot);

        // Create a new instance
        m_pyInstance = m_pyInstanceClass();

        // Save the python part of the endpoint
        m_pyInstance.attr("IEndpoint") = m_global.m_pyEndpoint;

        // WHICH NODE this is, the engine's own record of it. An instance
        // that asks for its credential has to name the node asking, and it
        // cannot read the IGlobal's copy: the attribute lookup does not
        // reach through. Written here, where the engine knows it
        m_pyInstance.attr("_rr_node") = std::string(pipeType.id);

        // The global of the binding's configuration - never one built from
        // another configuration
        m_pyInstance.attr("IGlobal") = m_slot->global;

        // Our functions, for this binding only (R325): the slot's filter
        // instance serves every binding the slot takes, so the IInstance
        // holds it through a handle that refuses a use once this binding's
        // pipe is put back or serves another binding
        m_pyInstance.attr("instance") =
            makeBoundInstance(this, m_boundGeneration.load());

        // <deprecated>
        //		This is for compatability but it is ambiguous
        m_pyInstance.attr("endpoint") = m_global.m_pyEndpoint;
        // <deprecated>

        // The binding's caller context, when the opener stamped one
        if (pipe && pipe->caller())
            m_pyInstance.attr("_caller") = pipe->caller();

        // If it has a begin instance, call it
        if (m_pyMethods & PythonMethod::BeginInstance) {
            LifecycleScope lifecycle;  // R577
            m_pyInstance.attr("beginInstance")();
        }
        return {};
    };

    auto ccode = callPython(python);

    // A constructor that failed half way leaves no instance: the binding
    // stays recorded (putPipe ends it), the node is simply not there, and
    // the control's global is not held
    if (ccode) {
        engine::python::LockPython lock;

        m_pyInstance = {};
        m_global.releaseSlot(m_slot);
    }

    return ccode;
}

//-------------------------------------------------------------------------
/// @details
///		Per-binding destructor (plan 4.1 rule 2): endInstance() when the
///		node defines it, then the instance is dropped. The handle is
///		taken off this filter BEFORE endInstance runs, so a node that
///		fails on its way out still leaves nothing behind
//-------------------------------------------------------------------------
//-------------------------------------------------------------------------
// THE LIFECYCLE MARK (R577)
//
// A counter rather than a flag: a lifecycle callback can reach another
// (endInstance ending a sub-pipe whose own endInstance runs), and an inner
// scope leaving must not clear the outer's mark
//-------------------------------------------------------------------------
namespace {
thread_local unsigned g_inLifecycle = 0;
}  // namespace

LifecycleScope::LifecycleScope() noexcept { ++g_inLifecycle; }
LifecycleScope::~LifecycleScope() noexcept { --g_inLifecycle; }
bool LifecycleScope::inside() noexcept { return g_inLifecycle != 0; }

Error IPythonInstanceBase::endBinding() noexcept {
    LOGPIPE();

    const auto python = localfcn()->Error {
        if (!m_pyInstance) return {};

        auto instance = _mv(m_pyInstance);
        m_pyInstance = {};

        if (m_pyMethods & PythonMethod::EndInstance) {
            // TEARDOWN IS NODE CODE TOO. The hook is called here directly,
            // with no chain mark, so a guard written on InChain::innermost()
            // does not fire inside it - which let node code in endInstance
            // name a caller= to getPipe and choose whose IGlobal the new
            // tree's nodes run on. The mark says "a node's lifecycle
            // callback is running on this thread" so that guard fires
            // (R577)
            LifecycleScope lifecycle;
            instance.attr("endInstance")();
        }
        return {};
    };

    auto ccode = callPython(python);

    // The hold on the control's global ends with the binding, whatever
    // endInstance did: it touches the slot, so the idle clock starts now
    _block() {
        engine::python::LockPython lock;

        m_global.releaseSlot(m_slot);
    }

    return ccode;
}

//-------------------------------------------------------------------------
/// @details
///		Begins the filter for its slot. Per-binding state is beginBinding's
//-------------------------------------------------------------------------
Error IPythonInstanceBase::beginFilterInstance() noexcept {
    LOGPIPE();

    if (m_boundError) return m_boundError;

    // The node's instance is NOT built here: it is constructed per
    // binding on the first touch (beginBinding). The filter object itself
    // stays with the slot
    return Parent::beginFilterInstance();
}

//-------------------------------------------------------------------------
/// @details
///		Ends the filter for its slot
//-------------------------------------------------------------------------
Error IPythonInstanceBase::endFilterInstance() noexcept {
    LOGPIPE();

    if (m_boundError) return m_boundError;

    // A binding still in progress (the endpoint closing under an open
    // pipe) is ended with the filter
    auto ccode = releaseBinding();

    return checkCallParent(ccode) ? Parent::endFilterInstance() : ccode;
}
}  // namespace engine::store::pythonBase
