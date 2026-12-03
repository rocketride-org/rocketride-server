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

//-----------------------------------------------------------------------------
//
//	The class definition for Windows file system node
//
//-----------------------------------------------------------------------------
#pragma once

namespace rocketride::store::python_base {
namespace py = pybind11;
using namespace pybind11::literals;

class IPythonGlobalBase;
class IPythonInstanceBase;

//-------------------------------------------------------------------------
/// @details
///		Marks the thread while the engine runs a node's LIFECYCLE callback
///		- `endInstance` and its kin - which no chain mark covers.
///
///		WHY A SECOND MARK AND NOT `InChain`. The guards that ask "is this
///		node code?" ask `InChain::innermost()`, which is set on a lane and
///		on a call through a node's handle (BoundCall). A lifecycle callback
///		is invoked DIRECTLY by the engine (endBinding calls the hook), so
///		`innermost()` is null there and a guard written on it does not fire
///		during teardown: node code in `endInstance` could name a `caller=`
///		to getPipe and choose which caller's IGlobal the new tree's nodes
///		run on. Marking the hook with an `InChain` instead would also make
///		`InChain::isInside` true for that pipe, which putPipe uses to
///		refuse a node putting its own pipe back - a behaviour change wider
///		than the hole being closed. So the lifecycle window has its own
///		mark, and only the guards that should fire on it read it
//-------------------------------------------------------------------------
class ROCKETRIDE_CORE_API LifecycleScope {
public:
    LifecycleScope() noexcept;
    ~LifecycleScope() noexcept;
    LifecycleScope(const LifecycleScope &) = delete;
    LifecycleScope &operator=(const LifecycleScope &) = delete;

    /// True while this thread is inside a node's lifecycle callback. Nested
    /// scopes count, so an inner one leaving does not clear an outer's mark
    static bool inside() noexcept;
};

//-------------------------------------------------------------------------
/// @details
///		The `instance` a node's IInstance holds for its binding (R325,
///		bindings.cpp): the slot's filter instance, usable only while the
///		pipe still holds the binding of the given generation
//-------------------------------------------------------------------------
py::object makeBoundInstance(IServiceFilterInstance *instance,
                             uint64_t generation);

//-------------------------------------------------------------------------
/// @details
///		Defines flags for optional API pipe methods, indicating whether
///     the method is implemented by the underlying python node or not.
///		Flush and Closing are two names of one hook, the flush pass: a
///		node's `flush`, or `closing`, its older name. At most one of the
///		two is ever set (IPythonInstanceBase's constructor)
//-------------------------------------------------------------------------
APUTIL_DEFINE_ENUM_BITMASK(
    PythonInstanceMethod, 0, 26, None = 0,

    BeginInstance = BIT(0), EndInstance = BIT(1),

    CheckChanged = BIT(2), Control = BIT(3), Open = BIT(4), Closing = BIT(5),
    Close = BIT(6),

    WriteTag = BIT(7), WriteText = BIT(8), WriteTable = BIT(9),
    WriteWords = BIT(10), WriteAudio = BIT(11), WriteVideo = BIT(12),
    WriteImage = BIT(13), WriteQuestions = BIT(14), WriteAnswers = BIT(15),
    WriteClassifications = BIT(16), WriteClassificationContext = BIT(17),
    WriteDocuments = BIT(18),

    GetPermissions = BIT(19), OutputPermissions = BIT(20),
    GetPermissionsBulk = BIT(21), GetThreadCount = BIT(22),

    WriteJson = BIT(23), Flush = BIT(24));

//-------------------------------------------------------------------------
/// @details
///		Define the endpoint
//-------------------------------------------------------------------------
class IPythonEndpointBase : public IServiceEndpoint {
public:
    using Config = IServiceConfig;
    using Parent = IServiceEndpoint;
    using Parent::Parent;

    friend IPythonGlobalBase;
    friend IPythonInstanceBase;

    //-----------------------------------------------------------------
    ///	@details
    ///		The trace flag for this component
    //-----------------------------------------------------------------
    static constexpr auto LogLevel = Lvl::Python;

    //-----------------------------------------------------------------
    // Constructor/destructor
    //-----------------------------------------------------------------
    IPythonEndpointBase(const FactoryArgs &args) noexcept;
    virtual ~IPythonEndpointBase() noexcept;

    //-----------------------------------------------------------------
    // Public API	: python_endpoint.cpp
    //		Controls starting/stopping the endpoint
    //-----------------------------------------------------------------
    virtual Error beginEndpoint(OPEN_MODE openMode) noexcept override;
    virtual Error signal(const Text &signal,
                         json::Value &param) noexcept override;
    virtual Error endEndpoint() noexcept override;

    //-----------------------------------------------------------------
    // Public API	: python_endpoint.config.cpp
    //		Configuration and validation
    //-----------------------------------------------------------------
    virtual Error getConfigSubKey(Text &key) noexcept override;
    virtual Error validateConfig(bool syntaxOnly) noexcept override;
    virtual Error getPipeFilters(IPipeFilters &filters) noexcept override;

    //-----------------------------------------------------------------
    // Public API	: python_endpoint.source.cpp
    // 		Source endpoint support
    //-----------------------------------------------------------------
    virtual Error scanObjects(Path &path,
                              const ScanAddObject &callback) noexcept override;

protected:
    virtual Error setConfig(const json::Value &jobConfig,
                            const json::Value &taskConfig,
                            const json::Value &serviceConfig) noexcept override;

private:
    //-------------------------------------------------------------
    /// @details
    ///		Handle to our module object
    //-------------------------------------------------------------
    py::object m_pyModule;

    //-------------------------------------------------------------
    /// @details
    ///		Handle to our python IEndpoint object
    //-------------------------------------------------------------
    py::object m_pyEndpoint;

    //-------------------------------------------------------------
    /// @details
    ///        The result of binding python objects to handles.
    //-------------------------------------------------------------
    Error m_boundError;
};

//-------------------------------------------------------------------------
/// @details
///		An IGlobal on a node is ended and dropped by the engine's idle
///		sweep once no binding has touched it for this long (plan 4.1 rule
///		1, 15 minutes), unless the server released its key first. The
///		next open rebuilds it from its config
//-------------------------------------------------------------------------
inline constexpr int CONST_IGLOBAL_IDLE_SECONDS = 900;

//-------------------------------------------------------------------------
/// @details
///		How often the engine-wide sweep runs over every node's controls
//-------------------------------------------------------------------------
inline constexpr int CONST_IGLOBAL_SWEEP_SECONDS = 60;

//-------------------------------------------------------------------------
/// @details
///		The sweep period in force, which a TEST may shorten, as it may
///		lower g_maxCallerSlots below: a case about the sweep thread cannot
///		wait a minute for it. Atomic: a test writes it while the thread
///		runs. Production never writes it
//-------------------------------------------------------------------------
extern std::atomic<std::chrono::milliseconds> g_sweepPeriod;

//-------------------------------------------------------------------------
/// @details
///		How long the engine's exit waits in stopSweep for a sweep that is
///		inside a node's endGlobal. Short of the 5 s the server gives a task
///		it stops (CONST_CANCEL_WAIT_TIMEOUT_SECONDS). A node that takes
///		longer meets the rest of the exit, which may wait for it again
//-------------------------------------------------------------------------
_const int CONST_IGLOBAL_STOP_SECONDS = 2;

//-------------------------------------------------------------------------
/// @details
///		How many live caller slots one control SHOULD hold on one node. An
///		IGlobal belongs to ONE CALLER, so a control with many users holds
///		callers x nodes IGlobals, each able to hold connections, clients
///		and a credential.
///
///		A SOFT cap, deliberately, and worth being exact about because the
///		word suggests otherwise. Honest work is never REFUSED: a new
///		caller's slot is always created. What the cap does is end ONE other
///		slot of that control - the least recently touched IDLE one - to
///		make room, and a slot an open binding holds is never taken.
///
///		It is not free, and the comment used to claim it was. That eviction
///		runs on the ARRIVING caller's thread, so that caller waits for the
///		victim's endGlobal before it builds its own slot. What it never
///		does is wait for a teardown ANOTHER thread is already running: the
///		victim's lock is taken with try_lock, and a held one gives up the
///		eviction rather than queueing behind it. So the wait is bounded by
///		one endGlobal of this control's own node, never by a stranger's.
///
///		So the count can go OVER:
///
///		- every slot of the control busy: nothing can be evicted, and the
///		  new slot is created over the cap;
///		- N new callers arriving together at cap-1: each checks before any
///		  inserts, so the overshoot is bounded by the number of concurrent
///		  first touches of that control on this node;
///		- one eviction per new caller, so after an overshoot the count
///		  comes back to the cap only through the idle sweep.
///
///		It is a bound on runaway growth, not an invariant
//-------------------------------------------------------------------------
inline constexpr size_t CONST_IGLOBAL_MAX_CALLER_SLOTS = 256;

//-------------------------------------------------------------------------
/// @details
///		The cap in force, which a TEST may lower. Reaching 256 live
///		callers honestly would mean building 256 Python IGlobals, so the
///		cap is a variable for the same reason the idle sweep's threshold
///		is a parameter: a test can ask for the behaviour without paying
///		for the scale. Production never writes it
//-------------------------------------------------------------------------
extern size_t g_maxCallerSlots;

//-------------------------------------------------------------------------
/// @details
///		Which IGlobal a binding runs on: the control it came through, the
///		caller inside it (their org and their user), and the FINGERPRINT
///		of the configuration its frame carries. One caller's IGlobal is
///		never another's, so to a caller the node looks like their own
///		engine.
///
///		The CONTROL SORTS FIRST, and that is load-bearing rather than
///		tidy: the slots of one control are then a contiguous range in an
///		ordered map, so "end every slot of this control" - what the
///		server sends when a control ends or its configuration changes - is
///		one walk from its first key, with no scan of other controls' slots
///		and no second index to keep in step.
///
///		THE FINGERPRINT SORTS LAST, and is in the key for a reason worth
///		stating: a request must run on an IGlobal built from ITS OWN
///		frame's configuration. Without it, a slot that stays held (the
///		shared anonymous slot under steady traffic) would go on serving a
///		configuration that had changed, because a release can only MARK a
///		held slot; and a pipe opened before a change, touching a node for
///		the first time after it, would build a slot from the old
///		configuration that later requests would then reuse. With it, each
///		of those gets its own slot and an old pipe simply finishes on the
///		old one. The release still retires the control's slots, so a
///		changed configuration leaves idle old slots for the sweep rather
///		than stale serving.
///
///		A caller with no user (an anonymous caller, and engine-level work
///		that names none) has an empty userId, so every such caller of one
///		control, org and configuration shares that control's own slot.
///		That is intended: the slot is then the control's, and what it
///		holds - including a credential - is the control's own, never one
///		person's
//-------------------------------------------------------------------------
struct SlotKey {
    Text controlId;
    Text orgId;
    Text userId;
    Text fingerprint;

    // Written out rather than through std::tie: this header has no
    // includes of its own, and the ORDER is the contract the range walk
    // depends on - the control first so its slots are contiguous, the
    // fingerprint last so a configuration change adds keys inside that
    // range rather than scattering them
    bool operator<(const SlotKey &other) const noexcept {
        if (controlId != other.controlId) return controlId < other.controlId;
        if (orgId != other.orgId) return orgId < other.orgId;
        if (userId != other.userId) return userId < other.userId;
        return fingerprint < other.fingerprint;
    }

    bool operator==(const SlotKey &other) const noexcept {
        return controlId == other.controlId && orgId == other.orgId
               && userId == other.userId && fingerprint == other.fingerprint;
    }

    //-----------------------------------------------------------------
    /// @details
    ///		The key as one string, for a log line only. An empty part
    ///		reads as "-" so a missing user cannot be mistaken for a
    ///		different control
    //-----------------------------------------------------------------
    Text text() const {
        const auto part = [](const Text &value) -> Text {
            return value.empty() ? Text{"-"} : value;
        };
        return part(controlId) + "/" + part(orgId) + "/" + part(userId) + "/"
               + part(fingerprint);
    }
};

//-------------------------------------------------------------------------
/// @details
///		What rocketlib reads as IGlobal.glb: one slot's view of the node.
///		The node is one C++ global; the configuration is the one that rode
///		the open of the slot's first binding (plan 5.3), so every IGlobal
///		object carries its own copy of this. The identity fields fill the
///		reserved `config.node` record (plan 5.6.4: id, name, provider =
///		logicalType, physicalType, capabilities, controlId). controlId
///		NAMES THIS SLOT'S CONTROL again, because a slot now belongs to one
///		caller of one control rather than to a configuration several
///		controls shared; it is empty only for the default slot, which no
///		control drives. The caller's org and user are deliberately NOT
///		here: no node asked for them, and a node that cannot read them
///		cannot key anything on a person by accident. connConfig is an OWNED
///		python dict built once at slot build, never a view into engine
///		memory, so a reference a node keeps past the idle sweep stays valid
//-------------------------------------------------------------------------
struct GlobalContext {
    Text controlId;
    Text id;
    Text name;
    Text logicalType;
    Text physicalType;
    uint32_t capabilities = 0;
    py::object connConfig;
};

//-------------------------------------------------------------------------
/// @details
///		Define the common class for this filter.
///
///		One C++ global per node; one Python IGlobal PER CALLER on it (plan
///		4.1 rule 1). The slots live in a map keyed by control + org + user
///		(SlotKey), so a caller's IGlobal is never another caller's and to
///		a caller the node looks like their own engine. A node may
///		therefore hold that caller's connections, clients and credentials
///		on its IGlobal; module scope stays shared and holds none of it.
///
///		A caller with no user shares one slot per control and org, so an
///		anonymous caller's IGlobal is the CONTROL's, and what it holds is
///		the control's own rather than one person's. A binding with no
///		caller at all (C++-driven work: a scan source, a test) binds the
///		default slot, the all-empty key, configured from the task file.
///
///		The slots are built LAZILY: the first binding of a caller (the
///		binder's first touch, beginBinding) builds that caller's slot
///		under its own lock - construct, inject IEndpoint and the glb,
///		beginGlobal() - so two requests of one caller wait on that lock
///		while different callers never wait on each other. Nothing is
///		built at launch. The CONFIGURATION a slot is built from is the one
///		ITS OWN FRAME carried, and nothing else: only a frame that starts
///		a binding carries one (an open, or a standalone tool call), and
///		the engine keeps no retained copy of a control's last
///		configuration to build another caller's slot from. A caller whose
///		slot does not exist yet, arriving on a frame that carries none,
///		is refused with "No configuration for IGlobal" even where another
///		caller of that control already holds one - because the
///		fingerprint of the configuration is part of the key, so a slot
///		built from one configuration can never serve a request carrying
///		another, and there is nothing honest to build this one from.
///
///		Slots are given back four ways. Every binding touches its slot
///		when it binds and when it releases, and the engine-wide sweep
///		(one thread, every CONST_IGLOBAL_SWEEP_SECONDS) ends and erases a
///		slot idle longer than CONST_IGLOBAL_IDLE_SECONDS with no open
///		binding. The server releases a CONTROL (releaseGlobals) when it
///		ends and whenever its resolved configuration or env changes,
///		which ends EVERY caller's slot of it - otherwise a caller would
///		keep a client, or a credential, built from a configuration that
///		is gone. Over CONST_IGLOBAL_MAX_CALLER_SLOTS slots for one
///		control the least recently touched IDLE slot is ended to make
///		room. In all four the retire protocol is the same, so an
///		endGlobal always runs for what the slot holds.
//-------------------------------------------------------------------------
class IPythonGlobalBase : public IServiceFilterGlobal {
public:
    using Config = IServiceConfig;
    using Parent = IServiceFilterGlobal;
    using Parent::Parent;
    using Clock = std::chrono::steady_clock;

    //-----------------------------------------------------------------
    ///	@details
    ///		The trace flag for this component
    //-----------------------------------------------------------------
    static constexpr auto LogLevel = Lvl::Python;

    //-----------------------------------------------------------------
    ///	@details
    ///		Allow the filter instance to see our private data. We can
    ///		either make it public, or limit the scope to
    ///		IPythonInstanceBase
    //-----------------------------------------------------------------
    friend IPythonInstanceBase;

    //-----------------------------------------------------------------
    /// @details
    ///		One caller's IGlobal on this node
    //-----------------------------------------------------------------
    struct GlobalSlot {
        //---------------------------------------------------------
        /// The node's IGlobal object for this key; empty until
        /// built
        //---------------------------------------------------------
        py::object global;

        //---------------------------------------------------------
        /// Serializes the build, the end and every binding's claim
        /// of this slot. Taken with the GIL RELEASED, so a waiter
        /// never holds the interpreter while the builder needs it
        //---------------------------------------------------------
        std::mutex lock;

        //---------------------------------------------------------
        /// When a binding last bound or released this slot. Atomic:
        /// releaseSlot writes it with no lock held and the sweep's
        /// candidate scan reads it under the map lock
        //---------------------------------------------------------
        std::atomic<Clock::time_point> lastTouch{Clock::now()};

        //---------------------------------------------------------
        /// beginGlobal() has run. Atomic: written under the slot
        /// lock, read under the map lock by globalKeys() and the
        /// sweep's candidate scan
        //---------------------------------------------------------
        std::atomic<bool> built{false};

        //---------------------------------------------------------
        /// Ended by the sweep, a release or the endpoint: no longer
        /// in the map, never served again. A waiter that wakes on a
        /// retired slot goes back to the map for a fresh one
        //---------------------------------------------------------
        bool retired = false;

        //---------------------------------------------------------
        /// Open bindings holding this slot: the sweep and a release
        /// skip a slot with any
        //---------------------------------------------------------
        std::atomic<int> bindings{0};

        //---------------------------------------------------------
        /// The key was released (releaseGlobals): the slot ends as
        /// soon as no binding holds it. Atomic and sequentially
        /// consistent, as `bindings` is: the release sets it and
        /// then reads `bindings`, a binding's release drops
        /// `bindings` and then reads it, so of the two racing at
        /// least one sees the other and the slot always ends
        //---------------------------------------------------------
        std::atomic<bool> released{false};

        //---------------------------------------------------------
        /// The slot's key in the map: a retire that starts from the
        /// slot (its last binding's release) erases it by this key
        //---------------------------------------------------------
        SlotKey key;

        //---------------------------------------------------------
        /// The slot's incarnation: a number unique within the
        /// engine process, given when the slot is built (buildSlot)
        /// and carried by every `>GLB` line about it, so the server
        /// tells this slot from a newer one of the same key that a
        /// claim built while this one was still held. Zero until
        /// built. Written and read under the slot lock
        //---------------------------------------------------------
        uint64_t incarnation = 0;
    };
    using SlotPtr = std::shared_ptr<GlobalSlot>;

    //-----------------------------------------------------------------
    // Constructor/destructor
    //-----------------------------------------------------------------
    IPythonGlobalBase(const FactoryArgs &args) noexcept;
    virtual ~IPythonGlobalBase() noexcept;

    //-----------------------------------------------------------------
    // Public API	: python_global.cpp
    //-----------------------------------------------------------------
    virtual Error beginFilterGlobal() noexcept override;
    virtual Error endFilterGlobal() noexcept override;

    virtual Error validateConfig() noexcept override;

    //-----------------------------------------------------------------
    /// @details
    ///		Bind a binding to ITS CALLER's IGlobal. The key is the one the
    ///		engine captured when it set the caller (control, org, user and
    ///		the configuration's fingerprint), passed in rather than
    ///		re-read here, because the caller dict is the object node code
    ///		holds. When the slot is not built yet,
    ///		`caller['config'][stackIndex]` is its configuration - every
    ///		frame that starts a binding carries one, and a write, close or
    ///		attached tool call runs on the pipe's existing caller. Builds
    ///		the slot on the first touch under its lock, counts the binding
    ///		and touches it. Must be called with the GIL held; it releases
    ///		the GIL while it waits for the slot
    ///	@param[in]	key
    ///		The slot's key, as captured at setCaller; all-empty for a
    ///		binding with no caller (the default slot)
    ///	@param[in]	config
    ///		The configuration list the binding's frame carried, captured
    ///		with the key at setCaller; null when it carried none
    ///	@param[in]	binding
    ///		The binding whose request is BUILDING the slot, written onto
    ///		the IGlobal for the length of beginGlobal so a credential
    ///		asked for there is asked for by that request; empty for work
    ///		the engine drives itself, which names no binding
    ///	@returns
    ///		The slot the binding holds until releaseSlot()
    //-----------------------------------------------------------------
    ErrorOr<SlotPtr> acquireSlot(const SlotKey &key, const py::object &config,
                                 const Text &binding = {}) noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		Release a binding's hold on its slot and touch it. The last
    ///		binding to let go of a released slot ends it (endGlobal) and
    ///		erases it. Must be called with the GIL held; it releases the
    ///		GIL while it waits for the slot
    //-----------------------------------------------------------------
    void releaseSlot(SlotPtr &slot) noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		The engine-wide sweep: on every node, end (endGlobal) and
    ///		erase each slot that no binding holds and that was last
    ///		touched longer than `idle` ago. The sweep thread calls this
    ///		with CONST_IGLOBAL_IDLE_SECONDS; a test may call it with any
    ///		threshold. An endGlobal that raises is logged to OPS and the
    ///		slot is erased anyway
    //-----------------------------------------------------------------
    static void sweepIdleGlobals(std::chrono::seconds idle) noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		Stop the sweep thread before Python shuts down: the thread
    ///		would otherwise call into an interpreter that is being taken
    ///		apart. Asks it to stop, waits for a sweep that is running now
    ///		and joins the thread. The globals stay registered. After a stop
    ///		that returned true the next global built starts a new thread,
    ///		which sleeps a whole period before its first sweep. Must be
    ///		called WITHOUT the GIL: the node's endGlobal it waits for needs
    ///		it
    ///	@param[in]	wait
    ///		The longest to wait. The engine's exit gives
    ///		CONST_IGLOBAL_STOP_SECONDS; a test may give any
    ///	@returns
    ///		true when no sweep thread is left; false when `wait` passed
    ///		first: the thread is asked to stop but still runs, and is
    ///		joined later, by the last global or the static destructor
    //-----------------------------------------------------------------
    static bool stopSweep(std::chrono::milliseconds wait) noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		Release a CONTROL's IGlobals on every node: EVERY caller's
    ///		slot of that control, in one step. A slot no binding holds
    ///		is ended (endGlobal) and erased now; a held slot is marked
    ///		and ends when its last binding releases it. The server sends this when the control
    ///		ends, and on every path that changes the control's resolved
    ///		configuration or env - otherwise a caller would keep a
    ///		client, or a credential, built from the old one. Idempotent:
    ///		an unknown control does nothing, and the empty control (the
    ///		default slot) is never released. An endGlobal that raises is
    ///		logged to OPS and the slot is erased anyway. Must be called
    ///		WITHOUT the GIL, as the sweep thread runs
    ///	@param[in]	controlId
    ///		The control whose IGlobals are released, for every caller
    ///	@param[in]	globalKey
    ///		ONE configuration's slots, by the fingerprint the server
    ///		stamps (its `globalKey`), or empty for every slot of the
    ///		control. The server names it on the release that follows a
    ///		CONFIGURATION CHANGE, carrying the key it is retiring: only
    ///		slots built from that configuration are released, so a caller
    ///		whose configuration did not change keeps its IGlobal instead
    ///		of paying for a rebuild. Empty keeps the older meaning, so an
    ///		engine serves an older server correctly
    //-----------------------------------------------------------------
    static void releaseGlobals(const Text &controlId,
                               const Text &globalKey = {}) noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		The keys holding an IGlobal on this node right now
    //-----------------------------------------------------------------
    std::vector<SlotKey> globalKeys() noexcept;

private:
    //-----------------------------------------------------------------
    // Private API	: python_global.cpp
    //-----------------------------------------------------------------
    Error buildSlot(GlobalSlot &slot, const Text &controlId,
                    json::Value connConfig, const Text &binding) noexcept;
    Error endSlot(GlobalSlot &slot) noexcept;
    void retireSlot(const SlotPtr &slot, const char *why) noexcept;
    void announceSlot(const GlobalSlot &slot, const char *action,
                      const char *why = nullptr) noexcept;
    void sweepIdle(Clock::time_point before) noexcept;
    void releaseKey(const Text &controlId, const Text &globalKey) noexcept;
    void capCallerSlots(const SlotKey &wanted) noexcept;
    static void forEachGlobal(
        const std::function<void(IPythonGlobalBase &)> &visit) noexcept;
    std::optional<size_t> stackIndex() noexcept;
    Text componentName() noexcept;
    GlobalContext makeContext(const Text &controlId,
                              const json::Value &connConfig);
    static void sweepProcess() noexcept;

    //-------------------------------------------------------------
    /// @details
    ///		The node package (serviceDef.nodePath or the logical type)
    ///		whose IGlobal/IValidator/IInstance files are imported as
    ///		submodules by name
    //-------------------------------------------------------------
    Text m_modulePath;

    //-------------------------------------------------------------
    /// @details
    ///		The factory kind the node was built with (the service
    ///		definition's `node`, "python"), resolved ONCE at
    ///		construction while the service is visible (a custom
    ///		service is only inside the starter's withCustomServices
    ///		scope); config.node.physicalType of every control. Empty
    ///		when the definition had none: then the stack's own
    ///		physicalType stands in
    //-------------------------------------------------------------
    Text m_physicalType;

    //-------------------------------------------------------------
    /// @details
    ///		Handle to the imported <path>.IGlobal (or, in config mode,
    ///		<path>.IValidator) submodule - empty when the file is absent
    //-------------------------------------------------------------
    py::object m_pyModule;

    //-------------------------------------------------------------
    /// @details
    ///		The IGlobal class every control's object is constructed
    ///		from: the node's own, or rocketlib.IGlobalBase when the node
    ///		ships no IGlobal.py
    //-------------------------------------------------------------
    py::object m_pyGlobalClass;

    //-------------------------------------------------------------
    /// @details
    ///		Handle to our python IEndpoint object
    //-------------------------------------------------------------
    py::object m_pyEndpoint;

    //-------------------------------------------------------------
    /// @details
    ///		CONFIG / PIPELINE_CONFIG mode only: the IValidator (the
    ///		node's own, or rocketlib.IValidatorBase) that validateConfig
    ///		runs. No control exists in config mode, so no slot does
    //-------------------------------------------------------------
    py::object m_pyValidator;

    //-------------------------------------------------------------
    /// @details
    ///		The IGlobals, keyed by control and caller (SlotKey; the
    ///		all-empty key is the default slot of a binding with no
    ///		caller). Ordered, and the control sorts first, so one
    ///		control's slots are a contiguous range. Guarded by
    ///		m_slotsLock, which is never held across a Python call
    //-------------------------------------------------------------
    std::map<SlotKey, SlotPtr> m_slots;

    std::mutex m_slotsLock;

    //-------------------------------------------------------------
    /// @details
    ///		This node's position in the task file's component list -
    ///		the index `caller['config']` is addressed by. None for a
    ///		node the open's config list does not address (a filter the
    ///		pipeline did not declare): such a node runs on its own
    ///		connConfig and never takes another component's by position
    //-------------------------------------------------------------
    std::optional<size_t> m_stackIndex;

    //-------------------------------------------------------------
    /// @details
    ///        The result of binding python objects to handles.
    //-------------------------------------------------------------
    Error m_boundError;

    //-------------------------------------------------------------
    /// @details
    ///		Set once the log has said this node defines both `flush`
    ///		and `closing`: every pipe's instance filter probes the node
    ///		class, and the node is named once, not once per pipe
    //-------------------------------------------------------------
    std::atomic<bool> m_flushAndClosingLogged{false};

    //-------------------------------------------------------------
    /// @details
    ///		How many sweeps or releases hold this global right now.
    ///		Guarded by s_registryLock: each pins every global it
    ///		snapshots before it lets the registry lock go
    ///		(forEachGlobal), and the destructor waits on s_registryIdle
    ///		until none holds it
    //-------------------------------------------------------------
    int m_sweepHold = 0;

    //-------------------------------------------------------------
    /// @details
    ///		Every live node global, for the engine-wide sweep, and the
    ///		one sweep thread: started with the first global, stopped
    ///		with the last, or before Python shuts down (stopSweep). The
    ///		sweep never calls into Python with the registry lock held (a
    ///		node's endGlobal may construct or destroy a global of its
    ///		own); it pins the globals instead
    //-------------------------------------------------------------
    static std::mutex s_registryLock;
    static std::condition_variable s_registryIdle;
    static std::set<IPythonGlobalBase *> s_registry;

    //-------------------------------------------------------------
    /// @details
    ///		How many sweep threads are inside sweepProcess, guarded by
    ///		s_registryLock; s_sweepEnded says one left. A count, not a
    ///		flag: a thread the last global retired may still be leaving
    ///		when the next global has started another
    //-------------------------------------------------------------
    static int s_sweepsInside;
    static std::condition_variable s_sweepEnded;
    static std::optional<async::Thread> s_sweeper;

    //-------------------------------------------------------------
    /// @details
    ///		The last incarnation given to a slot (GlobalSlot::incarnation)
    ///		on any node of this process. Atomic: slots of different keys
    ///		and nodes are built at once, each under its own slot lock only
    //-------------------------------------------------------------
    static std::atomic<uint64_t> s_lastIncarnation;
};

//-------------------------------------------------------------------------
/// @details
///		Define the instance class for this filter
//-------------------------------------------------------------------------
class IPythonInstanceBase : public IServiceFilterInstance {
public:
    using Config = IServiceConfig;
    using Parent = IServiceFilterInstance;
    using Parent::Parent;
    using PythonMethod = PythonInstanceMethod;

    //-----------------------------------------------------------------
    ///	@details
    ///		The trace flag for this component
    //-----------------------------------------------------------------
    static constexpr auto LogLevel = Lvl::Python;

    //-----------------------------------------------------------------
    // Constructor/destructor
    //-----------------------------------------------------------------
    IPythonInstanceBase(const FactoryArgs &args) noexcept;
    virtual ~IPythonInstanceBase();

    //-----------------------------------------------------------------
    // Public API	: python_instance.cpp
    //-----------------------------------------------------------------
    virtual Error beginFilterInstance() noexcept override;
    virtual Error endFilterInstance() noexcept override;

    //-----------------------------------------------------------------
    // Public API	: python_instance.source.cpp
    //		Source mode support
    //-----------------------------------------------------------------
    virtual uint32_t getThreadCount(
        uint32_t currentThreadCount) const noexcept override;
    virtual ErrorOr<bool> stat(Entry &entry) noexcept override;
    virtual Error checkChanged(Entry &object) noexcept override;
    virtual Error removeObject(Entry &object) noexcept override;
    virtual Error renderObject(ServicePipe &target,
                               Entry &object) noexcept override;

    //----------------------------------------------------------------
    // Public API	: python_instance.permissions.cpp
    //		Permissions support
    //-----------------------------------------------------------------
    virtual Error getPermissions(Entry &entry) noexcept override;
    virtual ErrorOr<size_t> getPermissions(
        std::vector<Entry> &entries) noexcept override;
    virtual ErrorOr<std::list<Text>> outputPermissions() noexcept override;

    //-----------------------------------------------------------------
    // Public API	: python_instance.target.cpp
    //		Supports target mode open/close
    //-----------------------------------------------------------------
    virtual Error control(py::object &control) noexcept override;
    virtual Error open(Entry &object) noexcept override;
    virtual Error closing() noexcept override;
    virtual Error close() noexcept override;

    //-----------------------------------------------------------------
    // Public API	: python-instance.data.cpp
    //		Supports tag/data lanes
    //-----------------------------------------------------------------
    virtual Error writeTag(const TAG *pTag) noexcept override;

    //-----------------------------------------------------------------
    // Public API	: python_instance.text.cpp
    //		Supports text lane
    //-----------------------------------------------------------------
    virtual Error writeText(const Utf16View &text) noexcept override;
    virtual Error writeTable(const Utf16View &text) noexcept override;

    //-----------------------------------------------------------------
    // Public API	: python_instance.words.cpp
    //		Supports word lane
    //-----------------------------------------------------------------
    virtual Error writeWords(const WordVector &textWords) noexcept override;

    //-----------------------------------------------------------------
    // Public API	: python_instance.json.cpp
    //		Supports json lane
    //-----------------------------------------------------------------
    virtual Error writeJson(const json::Value &jsonData) noexcept override;

    //-----------------------------------------------------------------
    // Public API	: python_instance.avi.cpp
    //		Supports avi lanes
    //-----------------------------------------------------------------
    virtual Error writeAudio(
        const AVI_ACTION action, Text &mimeType,
        const pybind11::bytes &streamData) noexcept override;
    virtual Error writeVideo(
        const AVI_ACTION action, Text &mimeType,
        const pybind11::bytes &streamData) noexcept override;
    virtual Error writeImage(
        const AVI_ACTION action, Text &mimeType,
        const pybind11::bytes &streamData) noexcept override;

    //-----------------------------------------------------------------
    // Public API	: python_instance.classification.cpp
    //		Supports the classification lane
    //-----------------------------------------------------------------
    virtual Error writeClassifications(
        const json::Value &classifications,
        const json::Value &classificationPolicy,
        const json::Value &classificationRules) noexcept override;
    virtual Error writeClassificationContext(
        const json::Value &classifications) noexcept override;

    //-----------------------------------------------------------------
    // Public API	: python-instance.question.cpp
    //		Supports the question/answer lane
    //-----------------------------------------------------------------
    virtual Error writeQuestions(
        const pybind11::object &question) noexcept override;
    virtual Error writeAnswers(
        const pybind11::object &answers) noexcept override;

    //-----------------------------------------------------------------
    // Public API	: python_instance.documents.cpp
    //		Supports documents lane
    //-----------------------------------------------------------------
    virtual Error writeDocuments(
        const pybind11::object &documents) noexcept override;

    //-----------------------------------------------------------------
    // Public API	: Utilities
    //-----------------------------------------------------------------
    //-----------------------------------------------------------------
    /// @details
    ///		The node's IInstance for the CURRENT binding, constructed on
    ///		first use (plan 4.1 rule 2). Throws the bind error, so a
    ///		caller inside callPython sees it as the call's error. Must be
    ///		called with the GIL held
    //-----------------------------------------------------------------
    py::object &boundInstance();

    //-----------------------------------------------------------------
    /// @details
    ///		The instance as built: none while this binding has not
    ///		touched the node
    //-----------------------------------------------------------------
    py::object getPythonInstance() const noexcept { return m_pyInstance; }

    //-----------------------------------------------------------------
    // Binding lifetime - python_instance.cpp
    //-----------------------------------------------------------------
    virtual Error beginBinding() noexcept override;
    virtual Error endBinding() noexcept override;
    const Url &getTargetObjectUrl() const noexcept { return m_targetObjectUrl; }
    const Text &getTargetObjectPath() const noexcept {
        return m_targetObjectPath;
    }

private:
    //-------------------------------------------------------------
    // Reference to the bound global
    //-------------------------------------------------------------
    IPythonGlobalBase &m_global;

    //-------------------------------------------------------------
    // Reference to the bound pipe
    //-------------------------------------------------------------
    IPythonEndpointBase &m_endpoint;

    //-------------------------------------------------------------
    /// @details
    ///		The node's IInstance class, probed once when the filter is
    ///		built; instances are constructed from it per binding
    //-------------------------------------------------------------
    py::object m_pyInstanceClass;

    //-------------------------------------------------------------
    /// @details
    ///		Handle to the IInstance object of the CURRENT binding; none
    ///		between bindings
    //-------------------------------------------------------------
    py::object m_pyInstance;

    //-------------------------------------------------------------
    /// @details
    ///		The IGlobal slot its caller's key names, held by the current binding
    ///		on the global (plan 4.1 rule 1); released with the binding
    //-------------------------------------------------------------
    IPythonGlobalBase::SlotPtr m_slot;

    //-------------------------------------------------------------
    /// @details
    ///		The list of the optional methods that the driver have.
    //-------------------------------------------------------------
    PythonMethod m_pyMethods{};

    //-------------------------------------------------------------
    /// @details
    ///		Path to current target object to upload.
    //-------------------------------------------------------------
    Text m_targetObjectPath;

    //-------------------------------------------------------------
    /// @details
    ///        The result of binding python objects to handles.
    //-------------------------------------------------------------
    Error m_boundError;
};
}  // namespace rocketride::store::python_base
