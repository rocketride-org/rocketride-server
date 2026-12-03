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
//	Declares the interface for services and their pipes
//
//-----------------------------------------------------------------------------
#pragma once

//-----------------------------------------------------------------------------
// Define the types for the pipe
//-----------------------------------------------------------------------------
namespace rocketride::store::filter::pipe {
class IFilterGlobal;
class IFilterInstance;

//-------------------------------------------------------------------------
/// @details
///		Declare our factory info
//-------------------------------------------------------------------------
inline constexpr auto Type = "pipe"_itv;

//-------------------------------------------------------------------------
///	@details
///		The trace flag for this filter
//-------------------------------------------------------------------------
inline constexpr auto Level = Lvl::ServicePipe;

//-------------------------------------------------------------------------
/// @details
///		The fields of a binding's caller that decide which IGlobal its
///		nodes run on, as the engine read them when it set the caller:
///		the control it came through, the caller's org and user, and the
///		fingerprint of the configuration its frame carried.
///
///		Held here, on the pipe, rather than read from the caller dict at
///		each node's first touch: that dict is the object node code reads
///		as self.caller, so a node that changed a field in it would change
///		which slot the nodes below it in the pipe bind to, and under
///		per-caller IGlobals that is another caller's slot
//-------------------------------------------------------------------------
struct CallerKey {
    Text controlId;
    Text orgId;
    Text userId;
    Text fingerprint;

    /// The configuration list the frame carried, captured with the key so a
    /// slot keyed by a fingerprint is built from the configuration that
    /// fingerprint names. A handle, not a copy: null when the frame carried
    /// none
    py::object config;
};

//-------------------------------------------------------------------------
/// @details
///		Define the common class for this filter
//-------------------------------------------------------------------------
class IFilterGlobal : public IServiceFilterGlobal {
public:
    using Config = IServiceConfig;
    using Parent = IServiceFilterGlobal;
    using Parent::Parent;

    //-----------------------------------------------------------------
    ///	@details
    ///		The trace flag for this component
    //-----------------------------------------------------------------
    static constexpr auto LogLevel = Level;

    //-----------------------------------------------------------------
    /// @details
    ///		Declare our factory info
    //-----------------------------------------------------------------
    static constexpr auto Factory = Factory::makeFactory<IFilterGlobal, Parent>(Type);

    //-----------------------------------------------------------------
    // Constructor/destructor
    //-----------------------------------------------------------------
    virtual ~IFilterGlobal() noexcept;
    IFilterGlobal(const FactoryArgs &args) noexcept : Parent(args) {};

    //-----------------------------------------------------------------
    // Public API
    //-----------------------------------------------------------------
    Error beginFilterGlobal() noexcept override;
    Error endFilterGlobal() noexcept override;

    Error beginObjectMetrics(size_t pipeId, Entry &entry) noexcept;
    Error endObjectMetrics(size_t pipeId, Entry &entry) noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		The engine's metrics entry points: the four task hooks
    ///		and the snapshot's build and written calls. ai.web.metrics
    ///		hands them to the engine once, as it is first imported
    ///		(engLib._bindMetrics); the engine holds them from then on and
    ///		never looks a name up again, so node code that rebinds a
    ///		public Python name cannot redirect them. Set once, under the
    ///		GIL; leaked on purpose, so nothing is released after the
    ///		interpreter has ended
    //-----------------------------------------------------------------
    struct MetricsEntry {
        py::object build;
        py::object written;
        py::object taskBegin;
        py::object objectBegin;
        py::object objectEnd;
        py::object taskEnd;
        // The longest line the server's reader takes: a longer snapshot
        // line is never written, nor marked written
        size_t lineLimit = 0;
    };
    static inline MetricsEntry *metricsEntry = nullptr;

private:
    //-----------------------------------------------------------------
    // Private API
    //-----------------------------------------------------------------
    Error callMetrics(py::object MetricsEntry::*hook, size_t pipeId = 0,
                      Entry *entry = nullptr) noexcept;

    //-----------------------------------------------------------------
    ///	@details
    ///		The task id of this task
    //-----------------------------------------------------------------
    Text m_taskId;

    //-----------------------------------------------------------------
    /// @details
    ///		Declare our metrics object - this is used to notify the
    ///		metrics manager that we have started/ended an object
    //-----------------------------------------------------------------
    py::object m_metrics{};
};

//-------------------------------------------------------------------------
/// @details
///		Define the instance class for this filter
//-------------------------------------------------------------------------
class IFilterInstance : public IServiceFilterInstance {
public:
    using Config = IServiceConfig;
    using Parent = IServiceFilterInstance;
    using Parent::Parent;

    //-----------------------------------------------------------------
    ///	@details
    ///		The trace flag for this component
    //-----------------------------------------------------------------
    static constexpr auto LogLevel = Level;

    //-----------------------------------------------------------------
    /// @details
    ///		Declare our factory info
    //-----------------------------------------------------------------
    static constexpr auto Factory = Factory::makeFactory<IFilterInstance, Parent>(Type);

    //-----------------------------------------------------------------
    // Constructor/destructor
    //-----------------------------------------------------------------
    IFilterInstance(const FactoryArgs &args) noexcept;
    virtual ~IFilterInstance() noexcept;

    //-----------------------------------------------------------------
    // Target mode functions
    //-----------------------------------------------------------------
    virtual Error open(Entry &entry) noexcept override;
    virtual Error close() noexcept override;

    //-----------------------------------------------------------------
    ///		Our global data
    //-----------------------------------------------------------------
    std::shared_ptr<IFilterGlobal> global;

    //-----------------------------------------------------------------
    // Binding identity - set by IServiceEndpoint::getPipe() each time
    // this pipe is handed out. The slot `pipeId` is reused; the trace
    // id never is.
    //-----------------------------------------------------------------

    //-----------------------------------------------------------------
    /// @details
    ///		The request tree this pipe currently serves: minted from the
    ///		process-wide counter when the pipe starts a tree, or the id of
    ///		the live tree it joined. Every pipe of one tree carries the
    ///		same id; 0 when the pipe has never been handed out
    //-----------------------------------------------------------------
    uint64_t traceId = 0;

    //-----------------------------------------------------------------
    /// @details
    ///		Trace level of the current binding - every trace gate on the
    ///		pipe reads this, never the endpoint default
    //-----------------------------------------------------------------
    PIPELINE_TRACE_LEVEL traceLevel = PIPELINE_TRACE_LEVEL::NONE;

    //-----------------------------------------------------------------
    /// @details
    ///		Nesting depth of Binder::callMethods on this pipe - the
    ///		recursion guard (CONST_MAX_BIND_DEPTH)
    //-----------------------------------------------------------------
    std::atomic<int> bindDepth{0};

    //-----------------------------------------------------------------
    /// @details
    ///		The request's cancel state, ONE atomic word holding two bits:
    ///		REQUEST_CANCELLED once the caller's cancel was accepted, and
    ///		REQUEST_CLOSING once the pipe's close pass has begun. Both
    ///		moments change the word with an atomic read-modify-write
    ///		(requestCancel, beginClosePass), so every cancel is ordered
    ///		against the start of the close pass: it lands wholly before
    ///		it (accepted: the flush pass stops at the next node and the
    ///		object fails before any node's close hook) or wholly after it
    ///		(too late: nothing changes and the real result is returned).
    ///		Binder::callMethods refuses every lane but close with
    ///		Ec::Cancelled once a cancel was accepted. One binding is one
    ///		request: cleared by getPipe() when the slot is handed out
    //-----------------------------------------------------------------
    std::atomic<uint32_t> requestState{0};

    //-----------------------------------------------------------------
    /// @details
    ///		Ask to cancel the request, from any thread
    ///	@returns
    ///		true when the request is cancelled (accepted now, or by an
    ///		earlier cancel); false when the close pass has already begun
    ///		and the cancel is too late
    //-----------------------------------------------------------------
    ROCKETRIDE_CORE_API bool requestCancel() noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		Whether a cancel was accepted for the current binding
    //-----------------------------------------------------------------
    ROCKETRIDE_CORE_API bool isCancelled() const noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		Mark the close pass begun: from here a cancel is refused as
    ///		too late. Called by close() between the flush pass and the
    ///		close pass
    ///	@returns
    ///		true when a cancel was accepted before this moment
    //-----------------------------------------------------------------
    bool beginClosePass() noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		Clear the cancel state for a new binding of the slot
    //-----------------------------------------------------------------
    void resetRequestState() noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		The binding generation: bumped by every getPipe() that hands
    ///		this pipe out. Each instance of the chain binds to it on its
    ///		first touch and is ended by putPipe() (plan 4.1 rule 2);
    ///		0 = never handed out. Atomic: a node's handle reads
    ///		it from any thread
    //-----------------------------------------------------------------
    std::atomic<uint64_t> generation{0};

    //-----------------------------------------------------------------
    /// @details
    ///		Set by putPipe() once the binding's endInstance pass is done,
    ///		cleared by the getPipe() that hands the pipe out again: from
    ///		then on a node's handle refuses a new call
    //-----------------------------------------------------------------
    std::atomic<bool> closing{false};

    //-----------------------------------------------------------------
    /// @details
    ///		Calls a node's handle has made into this pipe's instances and
    ///		not finished: putPipe() waits for them, a bounded time,
    ///		before the pipe can serve another binding, so a call another
    ///		thread started during this binding never lands in the next
    //-----------------------------------------------------------------
    std::atomic<int> inflight{0};

    //-----------------------------------------------------------------
    /// @details
    ///		The generation putPipe() is ending, and the thread ending it,
    ///		set at the start of putPipe(): from then on an instance
    ///		of the chain is bound to that generation only by the ending
    ///		thread itself (a node's endInstance writing on into the next
    ///		node), never by another thread's call, which would construct
    ///		a node the endInstance pass has already passed and leave it
    ///		bound. Cleared by the getPipe() that hands the pipe out again
    //-----------------------------------------------------------------
    std::atomic<uint64_t> endingGeneration{0};
    std::atomic<std::thread::id> endingThread{};

    //-----------------------------------------------------------------
    /// @details
    ///		Unused: the place of the v3 layout's `quarantined` flag, kept
    ///		the same size so the members after it keep their offsets
    ///		. Its role is quarantinedGeneration's, at the class's
    ///		end
    //-----------------------------------------------------------------
    std::atomic<bool> quarantinedReserved{false};

    //-----------------------------------------------------------------
    /// @details
    ///		Take the quarantine mark to give the pipe back: only while
    ///		a generation is marked and no call is in flight, and only
    ///		that generation's mark (compare and exchange), so it is
    ///		taken once. Called by putPipe() once it has set the mark,
    ///		and by every call that counts the pipe's last call out
    ///	@returns
    ///		true when this caller took the mark and gives the pipe back
    //-----------------------------------------------------------------
    bool takeQuarantine() noexcept;

    // A test's hook (none in the engine): runs in takeQuarantine() between
    // its read of the mark and its compare and exchange, the moment another
    // thread may move the mark on to a later binding's
    static inline std::function<void(IFilterInstance &)>
        takeQuarantineBeforeExchange;

    //-----------------------------------------------------------------
    /// @details
    ///		The binding generation whose one putPipe() a Python caller has
    ///		claimed, by compare and exchange before the teardown: a second
    ///		put of that binding, through any handle of it (a getPipe()
    ///		handle, its .pipe or its .next) and even one racing the first
    ///		through its endInstance pass, is refused before it touches the
    ///		pipe. The next getPipe()'s new generation is unclaimed
    //-----------------------------------------------------------------
    std::atomic<uint64_t> putGeneration{0};

    //-----------------------------------------------------------------
    /// @details
    ///		The binding's caller context (plan 5.3): set by the engine
    ///		inside getPipe() - from the parent's pipe for a sub-pipe,
    ///		from the opener's caller= for a new tree - copied into each
    ///		Python instance of the chain when the binder constructs it,
    ///		cleared by putPipe(). A null handle means no caller
    ///		(C++-driven work). The instance API exposes it read-only, so
    ///		node code cannot replace it.
    ///		Never keyed, never indexed: a node reaches only its own.
    ///
    ///		PRIVATE, with setCaller and clearCaller the only ways to move
    ///		it, because the key it implies (callerKey) must move with it:
    ///		a pooled pipe whose caller was cleared while its key stayed
    ///		would bind the PREVIOUS caller's IGlobal
    //-----------------------------------------------------------------
    const py::object &caller() const noexcept { return m_caller; }


    //-----------------------------------------------------------------
    /// @details
    ///		Take a PARENT's caller context and the key the engine captured
    ///		for it, together: a sub-pipe runs on its parent's binding, so
    ///		it must run on the same IGlobal, and re-reading the parent's
    ///		dict here would let a node that changed a field in it send the
    ///		sub-pipe elsewhere. C++ only, called in getPipe. Call it
    ///		holding the GIL
    ///	@param[in]	value
    ///		The parent's caller context
    ///	@param[in]	key
    ///		The parent's captured key
    ///	@param[in]	binding
    ///		The parent's binding, carried rather than re-read from the
    ///		caller: re-reading would take it from the dict node code
    ///		holds, so a node could change which request its sub-pipe's
    ///		egress is attributed to, and would find nothing at all on a
    ///		caller that is not a dict (a frozen one), which would attribute
    ///		the child to engine-level work instead of its parent's request
    //-----------------------------------------------------------------
    void adoptCaller(py::object value, CallerKey key, Text binding) {
        m_caller = std::move(value);
        m_callerKey = std::move(key);
        setBinding(std::move(binding));
    }

    //-----------------------------------------------------------------
    /// @details
    ///		Clear the caller context and the key it implies, TOGETHER: a
    ///		pipe whose caller was cleared while its key stayed would bind
    ///		the previous caller's IGlobal. putPipe and the instance's
    ///		destructor call this as the binding ends, so the next binding
    ///		of a pooled pipe starts with none of the last one's identity.
    ///		Call it holding the GIL
    //-----------------------------------------------------------------
    void clearCaller() {
        m_caller = {};
        m_callerKey = {};
    }

    //-----------------------------------------------------------------
    /// @details
    ///		The binding's correlationId, read from the caller
    ///		context when the opener sets it, under the GIL, and cleared
    ///		with it: what Binder::callMethods makes current on the thread
    ///		it dispatches each of this binding's calls on
    ///		(egress::BindingScope), so the C++ egress clients name it on
    ///		every request. Null for C++-driven work. Held as one immutable
    ///		shared string, since a node's handle may call from another
    ///		thread: every call takes a snapshot of the pointer with
    ///		no copy of the text, and a new binding replaces the pointer
    ///		whole. The pointer is read and replaced only through the
    ///		shared_ptr atomic functions: libc++ (the Linux and macOS
    ///		engines) has no std::atomic<std::shared_ptr>
    //-----------------------------------------------------------------
    std::shared_ptr<const Text> binding() const noexcept {
        return std::atomic_load_explicit(&m_binding,
                                         std::memory_order_acquire);
    }
    void setBinding(Text binding) noexcept {
        std::atomic_store_explicit(
            &m_binding,
            binding.empty() ? std::shared_ptr<const Text>{}
                            : std::make_shared<const Text>(std::move(binding)),
            std::memory_order_release);
    }

    //-----------------------------------------------------------------
    /// @details
    ///		Set the binding's caller context, and its binding from the
    ///		context's correlationId: a dict's key, or a frozen Caller's
    ///		attribute (rocketlib.filters.Caller). None, or no text there,
    ///		is no binding. Call it holding the GIL.
    ///
    ///		C++ only, and called in one place: getPipe(), as it hands the
    ///		pipe out. There is no Python door to it
    ///	@param[in]	value
    ///		The caller context, or None
    //-----------------------------------------------------------------
    void setCaller(py::object value) {
        Text binding;
        py::object id;
        CallerKey captured;
        if (py::isinstance<py::dict>(value)) {
            auto context = value.cast<py::dict>();
            if (context.contains("correlationId"))
                id = context["correlationId"];

            // The fields that decide WHICH IGLOBAL this binding's nodes run
            // on, read ONCE, here, where the engine itself sets the caller.
            // The dict is the same object node code reads as self.caller, so
            // a node could otherwise change which slot the nodes BELOW it in
            // the pipe bind to - and under per-caller IGlobals that would be
            // another caller's. Read from the engine's copy from here on
            // A field that is PRESENT but not a string fails the bind. It
            // must not read as empty: empty is the slot every caller with
            // no user of that control shares, so a bad value would quietly
            // join a caller to it instead of refusing
            const auto field = [&context](const char *name) -> Text {
                if (!context.contains(name)) return {};
                const py::object member = context[name];
                if (member.is_none()) return {};
                if (!py::isinstance<py::str>(member))
                    throw APERR(Ec::InvalidParam,
                                "The caller's", name,
                                "is not text, so which IGlobal this binding "
                                "runs on cannot be read");
                return Text{member.cast<std::string>()};
            };
            captured.controlId = field("controlId");
            captured.orgId = field("orgId");
            captured.userId = field("userId");
            captured.fingerprint = field("globalKey");

            // A control named with NO fingerprint is not refused: it keys a
            // slot with the fingerprint part empty. The server stamps one on
            // every frame, so that slot belongs to callers the server did
            // not stamp - C++-driven work, and a test - which carry no
            // server configuration either.
            //
            // Two such callers of one control and org therefore SHARE that
            // slot whatever configuration each was built from, since an
            // empty fingerprint tells two unstamped configurations apart
            // from nothing. That is the price of not refusing them, and it
            // reaches no server-stamped request: a stamped frame always has
            // a fingerprint, so it can never land on this slot
            // The CONFIGURATION this frame carried, captured with the key:
            // the slot is keyed by the fingerprint, and it must be built
            // from the configuration that fingerprint names, so the build
            // reads this handle rather than looking the key up in the dict
            // again. What remains possible, and is not worth a deep copy on
            // every binding: a node mutating the list's CONTENTS before its
            // own node is first touched, which can only change its own
            // caller's slot
            if (context.contains("config")) captured.config = context["config"];
        } else if (!value.is_none() && py::hasattr(value, "correlationId")) {
            id = value.attr("correlationId");
        }
        if (id && py::isinstance<py::str>(id))
            binding = id.cast<std::string>();
        m_caller = value.is_none() ? py::object{} : std::move(value);
        m_callerKey = std::move(captured);
        setBinding(std::move(binding));
    }

    //-----------------------------------------------------------------
    /// @details
    ///		Which IGlobal this binding's nodes run on, as the ENGINE read
    ///		it when it set the caller: the control, the caller's org and
    ///		user, and the fingerprint of the configuration the frame
    ///		carried. Captured rather than re-read per node, because the
    ///		caller dict is the one node code holds
    //-----------------------------------------------------------------
    const CallerKey &callerKey() const noexcept { return m_callerKey; }

private:
    // Only through std::atomic_load_explicit / std::atomic_store_explicit
    std::shared_ptr<const Text> m_binding;

    /// The key fields, read once in setCaller
    CallerKey m_callerKey;

    /// The caller context, moved only by setCaller and clearCaller
    py::object m_caller;

public:

    //-----------------------------------------------------------------
    /// @details
    ///		Emit one `>DBG` trace line for this binding, gated on
    ///		traceLevel >= METADATA. Fields, '*'-separated:
    ///		kind, pipeId, componentId, traceId, trace json. No engine-wide
    ///		pipe count: a holder of a shared engine must not learn it
    ///	@param[in]	kind
    ///		BEGIN / END / ENTER / LEAVE
    ///	@param[in]	componentId
    ///		The component the line refers to (the entry name for
    ///		BEGIN/END)
    ///	@param[in]	trace
    ///		The trace payload
    //-----------------------------------------------------------------
    void emitTrace(TextView kind, TextView componentId,
                   const json::Value &trace) noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		Emit a trace line for a filter instance: the component field
    ///		is its stack index (pipeType.stackIndex), or its type for a
    ///		filter the pipeline does not name
    //-----------------------------------------------------------------
    void emitTrace(TextView kind, IServiceFilterInstance *pInstance,
                   const json::Value &trace) noexcept;

    //=================================================================
    // Members added after the v3 layout, appended so every member
    // before them keeps its offset. A module built against an
    // older layout is still refused at load (abi.hpp): appending does
    // not keep a derived class's own members where they were
    //=================================================================

    //-----------------------------------------------------------------
    /// @details
    ///		The generation a putPipe() quarantined, 0 for none: set when
    ///		its wait for the calls in flight timed out. The pipe
    ///		stays busy, so getPipe() skips it (and builds another when
    ///		none is free), and the last of those calls to end gives it
    ///		back. Taken by compare and exchange of the generation, and
    ///		only while no call is in flight, so it is given back once,
    ///		and a count-out that stalled past the pipe's next binding
    ///		never takes that binding's mark
    //-----------------------------------------------------------------
    std::atomic<uint64_t> quarantinedGeneration{0};

    //-----------------------------------------------------------------
    /// @details
    ///		Threads the engine drives through this pipe's chain right
    ///		now, not counted in flight: a lane of callMethods, a
    ///		Python node's source-mode entry or a control, each counted by
    ///		the thread's outermost InChain mark of the pipe (a C++ driver,
    ///		or a holder writing through a raw instance). Python's putPipe
    ///		refuses while any thread drives the pipe: putPipe() would not
    ///		wait for it, and would free the slot under it
    //-----------------------------------------------------------------
    std::atomic<int> driving{0};

    //-----------------------------------------------------------------
    /// @details
    ///		The binding generation a getPipe() from Python handed out, 0
    ///		for none. Python's putPipe puts back only a binding
    ///		Python took: a binding a C++ driver took (pipetask's
    ///		processItem, a task's source pipe) is put back by its driver,
    ///		which writes through the raw pipe with no generation check,
    ///		so a put of it from Python freed the slot for the next getPipe
    ///		with the driver still writing into it, and the driver's own
    ///		put then ended the next binding. Unlike driving, it holds
    ///		between the driver's lanes too
    //-----------------------------------------------------------------
    std::atomic<uint64_t> pythonGeneration{0};

    //-----------------------------------------------------------------
    /// @details
    ///		Bindings putPipe()'s pass could not end, each with its
    ///		generation: a call from another thread was still building the
    ///		node (releaseBinding's Ec::Timeout). They are not ended under
    ///		that build; the pipe is quarantined, and its last call ends
    ///		them before the pipe is given back (endUnended), so no node is
    ///		left bound to a caller's binding, holding its global slot, for
    ///		the next request (third round, item 2). Each keeps the
    ///		request's binding, which its end runs in as the pass did
    ///		: the pipe's own is cleared by then
    //-----------------------------------------------------------------
    struct Unended {
        ServiceInstance instance;
        uint64_t generation = 0;
        std::shared_ptr<const Text> binding;
    };
    std::mutex unendedLock;
    std::vector<Unended> unended;

    // Record a binding the pass could not end, with the request's binding
    void deferEnd(const ServiceInstance &heldInstance, uint64_t heldGeneration,
                  std::shared_ptr<const Text> heldBinding) noexcept;

    // Whether any is recorded
    bool hasUnended() noexcept;

    // End every recorded binding still of its generation; the first error
    Error endUnended() noexcept;
};

//-------------------------------------------------------------------------
/// @details
///		Maximum nesting of Binder::callMethods on one pipe before the
///		call fails with Ec::Recursion
//-------------------------------------------------------------------------
inline constexpr int CONST_MAX_BIND_DEPTH = 64;

//-------------------------------------------------------------------------
/// @details
///		The bits of IFilterInstance::requestState: the caller's cancel was
///		accepted, and the close pass has begun
//-------------------------------------------------------------------------
inline constexpr uint32_t REQUEST_CANCELLED = 0x1;
inline constexpr uint32_t REQUEST_CLOSING = 0x2;
}  // namespace rocketride::store::filter::pipe
