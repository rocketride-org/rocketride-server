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

#pragma once

namespace rocketride::task {
class IPipeTaskBase;
}

namespace rocketride::store {
//-------------------------------------------------------------------------
/// Declare our types
//-------------------------------------------------------------------------
namespace py = pybind11;
using ScanPaths = std::function<Error(std::vector<Path> &)>;
using ScanAddObject = std::function<Error(Entry &)>;
using IDict = python::IDict;

struct ENDPOINT_PARAM {
    std::optional<std::reference_wrapper<const json::Value>> jobConfig;
    std::optional<std::reference_wrapper<const json::Value>> taskConfig;
    std::optional<std::reference_wrapper<const json::Value>> serviceConfig;
    ENDPOINT_MODE endpointMode = ENDPOINT_MODE::NONE;
    OPEN_MODE openMode = OPEN_MODE::NONE;
    bool stackOnly = false;
    bool debug = false;
};

//-------------------------------------------------------------------------
/// @details
///		Define the return value IPipeFilters from the
///     endpoint.beginEndpoint. Note that it can return an array of filters
///     where each filter is either a string or a dict type object.
///     If it is a string, IPipeType names will be set to that string and
///     connConfig will be {}
//-------------------------------------------------------------------------
using IPipeFilterType = std::variant<Text, json::Value>;
using IPipeFilters = std::vector<IPipeFilterType>;

//-------------------------------------------------------------------------
/// @details
///		Compute the deterministic lifecycle (open/closing/close) walk order
///		for one region of a pipeline's data connections. A region is the set
///		of nodes a single `root` drives: the pipe head drives the source (-1)
///		region, and each control/invoke node drives the sub-pipeline it
///		reaches. Returns that region's pipeStack indices in topological order
///		(upstream-first, deterministic first-seen tie-break). `barriers` are
///		the other lifecycle roots - one reached by this region joins it but is
///		not expanded past; `claimed` nodes are already owned by an earlier
///		region and excluded. The defaults reproduce the single source-region
///		behavior (root -1, no barriers, nothing claimed).
///	@param[in]	connections
///		The endpoint's data connection table (fromIndex == -1 is the source).
///	@param[in]	root
///		The lifecycle root that seeds this region.
///	@param[in]	barriers
///		The other lifecycle roots (joined as members, not expanded past).
///	@param[in]	claimed
///		Nodes already owned by an earlier region; excluded from this one.
///	@returns
///		The region's ordered pipeStack indices, or Ec::InvalidParam if the
///		region contains a cycle.
//-------------------------------------------------------------------------
ErrorOr<std::vector<int>> computeLifecycleOrder(
    const std::vector<std::tuple<int, int, std::string>> &connections,
    int root = -1, const std::unordered_set<int> &barriers = {},
    const std::unordered_set<int> &claimed = {}) noexcept;

//-------------------------------------------------------------------------
/// @details
///		The full lifecycle partition of a pipeline: the head's region plus
///		one region per control root. `head` is the source (-1) region;
///		`control` pairs each control root's pipeStack index with the
///		topological order of the nodes it owns. Regions are disjoint.
//-------------------------------------------------------------------------
struct LifecycleRegions {
    std::vector<int> head;
    std::vector<std::pair<int, std::vector<int>>> control;
};

//-------------------------------------------------------------------------
/// @details
///		Partition a pipeline's connections into lifecycle regions - the head
///		region and one per control root (an invoked node) - and validate
///		ownership. `invokedNodes` is the list of controls-table targets (the
///		invoked nodes; duplicates and first-seen order are handled here). The
///		head claims first; each control root then claims what it reaches,
///		against the head's claim only so overlaps stay visible. Rejects:
///		  - a node reachable from two control roots (ambiguous owner),
///		  - a control root that owns a sub-pipeline AND is itself data-fed
///		    (its owning region would double-drive that sub-pipeline; a
///		    data-fed invoked node with NO sub-pipeline is allowed), and
///		  - a control root that data-reaches a node the main flow owns (its
///		    sub-pipeline must be exclusively its own, not shared with the
///		    main pipeline or a second start).
///	@param[in]	connections
///		The (fromIndex, toIndex, lane) data-connection table.
///	@param[in]	invokedNodes
///		The controls-table target indices (the invoked nodes).
///	@param[in]	nodeLabels
///		Display labels indexed by pipeStack index - the service title plus the
///		component id, e.g. `"Pipeline Tool" (pipe_tool_1)` - used to name nodes
///		in rejection messages. Optional: an index with no label falls back to
///		its number.
///	@returns
///		The lifecycle partition, or Ec::InvalidParam on a cycle in any region
///		or a rejected ownership shape.
//-------------------------------------------------------------------------
ErrorOr<LifecycleRegions> computeLifecycleRegions(
    const std::vector<std::tuple<int, int, std::string>> &connections,
    const std::vector<int> &invokedNodes,
    const std::vector<std::string> &nodeLabels = {}) noexcept;

//-------------------------------------------------------------------------
/// @details
///		One component of a pipeline's canonical stack (plan 7.2): its
///		stack index, the author's id (never part of the shape), its
///		provider and its wiring by stack index. `inputs` holds
///		(from index, lane) and `controls` (from index, classType), each
///		sorted and free of duplicates; an edge from a component outside
///		the stack is not wiring the engine builds, so it is not here.
//-------------------------------------------------------------------------
struct PipelineStackEntry {
    int index = -1;
    std::string id;
    std::string provider;
    std::vector<std::pair<int, std::string>> inputs;
    std::vector<std::pair<int, std::string>> controls;
};

//-------------------------------------------------------------------------
/// @details
///		The canonical stack of a pipeline: its components in stack order
///		(index 0 is the source, then every component the engine walks to
///		from it) and the SHAPE hash over that order.
//-------------------------------------------------------------------------
struct PipelineStack {
    std::vector<PipelineStackEntry> components;
    std::string hash;
};

//-------------------------------------------------------------------------
/// @details
///		Compute the canonical stack of a pipeline (plan 7.2). The members
///		are the ones generatePipelineStack has always walked: the source,
///		every component reachable from it over input edges, then every
///		component invoked (control edge) from a member, with its own data
///		consumers, until nothing more joins. The ORDER does not depend on
///		component ids or on the order the file lists components or edges:
///		a component's data consumers are walked by lane name, then
///		provider, then canonical form; the invoked components join by
///		classType, then provider, then canonical form. The canonical form
///		is the component's colour after refining provider labels over the
///		labelled data and control edges in both directions until the
///		partition is stable; the id breaks a tie that remains.
///
///		LIMIT: equal colours do not prove two components interchangeable.
///		Refinement cannot split some regular structures (for example four
///		identical branches off the source whose sinks are shared by
///		neighbouring pairs in a ring): there the id tie-break decides which
///		branch is walked first, and renaming ids can change the order and
///		so the hash. Two specs that differ only in ids get one hash
///		whenever refinement separates every component that is not
///		interchangeable with another, which covers chains, trees, forks,
///		symmetric branches and agents with their tools; for the rest the
///		cost is a second engine for one shape, never a wrong one.
///
///		Edges INTO the source (index 0) are not wiring the engine builds
///		(the source is the endpoint, never a stack filter), so they are
///		left out of the stack and the hash; edges out of it are kept.
///
///		The SHAPE hash is sha256 over the ordered list of (provider, input
///		edges by stack index and lane, control edges by stack index and
///		classType) plus the pipeline's `avoidMocks` flag. Ids, names,
///		positions, file order, UI data and every configuration value are
///		outside it.
///	@param[in]	pipeline
///		The pipeline object: `components` (each with `id`, `provider`,
///		`input`, `control`) and an optional `avoidMocks`
///	@param[in]	sourceId
///		The id of the component the stack is walked from
///	@returns
///		The canonical stack, or Ec::InvalidParam when two components share
///		an id or a stack member names no provider
//-------------------------------------------------------------------------
ErrorOr<PipelineStack> computePipelineStack(
    const json::Value &pipeline, const std::string &sourceId) noexcept;

//-------------------------------------------------------------------------
/// @details
///		Define the pipe stack we build
//-------------------------------------------------------------------------
struct IPipeType {
    Text id;
    Text logicalType;
    Text physicalType;
    uint32_t capabilities = 0;
    json::Value connConfig = json::Value();

    // The component's index in the pipeline's canonical stack
    // (computePipelineStack), what traces name it by; -1 for a filter the
    // pipeline does not name (the pipe head, an endpoint's own filters)
    int stackIndex = -1;

    // Default constructor
    IPipeType() {}

    // Constructor for three parameters
    IPipeType(const Text &identifier, const Text &logical, const Text &physical)
        : id(identifier), logicalType(logical), physicalType(physical) {}

    // Constructor for four parameters
    IPipeType(const Text &identifier, const uint32_t capabilities,
              const Text &logical, const Text &physical, json::Value &config)
        : id(identifier),
          capabilities(capabilities),
          logicalType(logical),
          physicalType(physical),
          connConfig(config) {}
};

using IPipeStack = std::vector<IPipeType>;
using IPipeConnections = std::vector<json::Value>;

//-------------------------------------------------------------------------
/// @details
///		Define the service endpoint
//-------------------------------------------------------------------------
class ROCKETRIDE_CORE_API IServiceEndpoint {
public:
    //-----------------------------------------------------------------
    // Explicitly delete the default constructor
    //-----------------------------------------------------------------
    IServiceEndpoint() = delete;

    //-----------------------------------------------------------------
    // Delete copy constructor and copy assignment operator. If you
    // get compile errors, you need to figure out why you are copying
    //-----------------------------------------------------------------
    IServiceEndpoint(const IServiceEndpoint &) = delete;
    IServiceEndpoint &operator=(const IServiceEndpoint &) = delete;

    //-----------------------------------------------------------------
    // Delete move constructor and move assignment operator. If you
    // get compile errors, you need to figure out why you are moving
    //-----------------------------------------------------------------
    IServiceEndpoint(IServiceEndpoint &&) = delete;
    IServiceEndpoint &operator=(IServiceEndpoint &&) = delete;

    //-----------------------------------------------------------------
    ///	@details
    ///		The trace flag for this component
    //-----------------------------------------------------------------
    static constexpr auto LogLevel = Lvl::ServiceEndpoint;

    //-----------------------------------------------------------------
    /// @details
    ///		Declare our factory type
    //-----------------------------------------------------------------
    static constexpr auto FactoryType = "iEndpoint";
    // Interfaces derived from this class share its factory registry, and every
    // method stored in it returns a pointer to this root
    using FactoryRoot = IServiceEndpoint;

    template <typename Buffer>
    auto __toString(Buffer &buff) const noexcept {
        buff << "[E]";
    }
    //-----------------------------------------------------------------
    /// @details
    ///		Factory args
    //-----------------------------------------------------------------
    struct FactoryArgs {
        IPipeType filter;
        uint32_t flags = 0;
    };

    //-----------------------------------------------------------------
    /// @details
    ///		Static factory hook to create the appropriate type
    //-----------------------------------------------------------------
    static ErrorOr<ServiceEndpointPtr> __factory(Location location,
                                                 uint32_t requiredFlags,
                                                 FactoryArgs args) noexcept {
        return Factory::find<IServiceEndpoint>(location, requiredFlags,
                                               args.filter.physicalType, args);
    }

    //-----------------------------------------------------------------
    // Constructor/destructor
    //-----------------------------------------------------------------
    virtual ~IServiceEndpoint();
    explicit IServiceEndpoint(const FactoryArgs &args) noexcept
        : pipeType(args.filter) {
        LOGPIPE();
    };

    //-----------------------------------------------------------------
    // Public functions - these are callbacks into the task
    //-----------------------------------------------------------------
    virtual Error taskWriteText(const Text &text) noexcept;
    virtual Error taskWriteWarning(const Entry &entry,
                                   const Error &ccode) noexcept;

    //-----------------------------------------------------------------
    // Public functions
    //-----------------------------------------------------------------
    virtual Error beginEndpoint(OPEN_MODE openMode) noexcept;
    virtual Error signal(const Text &signal, json::Value &param) noexcept;
    virtual Error getConfigSubKey(Text &key) noexcept;
    virtual Error getConfig(json::Value &serviceConfig) noexcept;
    virtual Error mapPath(const Url &sourceUrl, Url &targetUrl) noexcept;
    virtual Error endEndpoint() noexcept;

    //-----------------------------------------------------------------
    // Public functions - configurations support
    //-----------------------------------------------------------------
    virtual Error validateConfig(bool syntaxOnly) noexcept;

    //-----------------------------------------------------------------
    // Public functions - pipe support
    //-----------------------------------------------------------------
    virtual int getPipeCount() noexcept;

    // Hands out a pipe as a new BINDING. traceId 0 mints a new id and
    // starts a request tree at the given trace level; a non-zero traceId
    // joins that live tree: the pipe is stamped with THAT id and inherits
    // the tree's trace level. The argless form binds at the endpoint's
    // default level (the task file's pipelineTraceLevel).
    virtual ErrorOr<ServicePipe> getPipe(PIPELINE_TRACE_LEVEL traceLevel,
                                         uint64_t traceId = 0) noexcept;
    virtual ErrorOr<ServicePipe> getPipe() noexcept;

    // Hands out a pipe that starts a request tree under an id its CALLER
    // chose: the server numbers its requests itself (1, 2, 3 ... per
    // engine), so it knows a request's id before the request runs. The id
    // is below CONST_ENGINE_TRACE_BASE and no busy pipe holds it.
    ErrorOr<ServicePipe> getPipeAs(PIPELINE_TRACE_LEVEL traceLevel,
                                   uint64_t newTraceId) noexcept;

    // The one implementation the forms above run: join the live tree
    // traceId, or start a tree as newTraceId, or (both 0) start one under
    // the engine's own next id
    ErrorOr<ServicePipe> bindPipe(PIPELINE_TRACE_LEVEL traceLevel,
                                  uint64_t traceId,
                                  uint64_t newTraceId) noexcept;

    // Runs before getPipe() hands out a pipe; an error refuses it
    static inline std::function<Error()> pipeGate;
    virtual Error putPipe(ServicePipe &pipe) noexcept;

    // A test's hook (none in the engine): runs in putPipe() between its
    // first wait for the calls in flight and its ending mark, the moment
    // a call counted in after the wait reads no mark
    static inline std::function<void(const ServicePipe &)> putPipeBeforeMark;

    // Mark a pipe free for the next getPipe(): the end of putPipe(), or of
    // the last late call into a pipe putPipe() quarantined
    void releasePipe(const ServicePipe &pipe) noexcept;

    // The last call out of a pipe (BoundCall's count-out): gives the pipe
    // back if putPipe() quarantined it, counted on m_pipeOps throughout, so
    // endPipeCalls() waits for it to finish (review of #3750)
    void givePipeBack(const ServicePipe &pipe) noexcept;

    // Refuse new calls into every pipe's instances and wait, a bounded time,
    // for those in flight and the quarantines they give back; false if one
    // is still running (endEndpoint() then leaves the endpoint whole, R351)
    bool endPipeCalls() noexcept;

    // Count a getPipe() (put false) or putPipe() (put true) in on
    // m_pipeOps, or refuse it once the endpoint is ending
    Error admitPipeOp(bool put) noexcept;

    // endEndpoint(), as a task's owner ends an endpoint: an end left whole
    // by a call still in flight is waited for and retried, bounded
    // (endRetries), so the node's endEndpoint, endInstance and endGlobal run
    // once the call counts out (review of 262, item 2)
    Error endEndpointRetrying() noexcept;

    // How many times endEndpointRetrying() ends again, and how long each end
    // waits for the calls into the pipes (endPipeCalls); 5 and 5 s, so 30 s
    // in all. A test may lower them
    static inline int endRetries = 5;
    static inline std::chrono::milliseconds endWait{5000};

    // One filter of a pipe's stack, copied out under m_stackLock, none if
    // there is no such filter: a getPipe() on another thread may push a
    // stack meanwhile and move m_instanceStacks (review of 262, item 1)
    ServiceInstance stackFilter(size_t pipeId, size_t index) noexcept;

    // Trace level names on the wire: none / metadata / summary / full
    static bool parseTraceLevel(TextView name,
                                PIPELINE_TRACE_LEVEL &level) noexcept;
    static TextView traceLevelName(PIPELINE_TRACE_LEVEL level) noexcept;

    //-----------------------------------------------------------------
    // Public functions - Statics to get a specified type and
    // allocate a new endpoint
    //-----------------------------------------------------------------
    static ErrorOr<Text> getLogicalType(
        const json::Value &serviceConfig) noexcept;
    static ErrorOr<Text> getPhysicalType(
        const json::Value &serviceConfig) noexcept;
    static ErrorOr<ServiceEndpoint> getEndpoint(ENDPOINT_MODE endpointMode,
                                                ENDPOINT_PARAM &param) noexcept;
    static ErrorOr<ServiceEndpoint> getSourceEndpoint(
        ENDPOINT_PARAM &&param) noexcept;
    static ErrorOr<ServiceEndpoint> getTargetEndpoint(
        ENDPOINT_PARAM &&param) noexcept;

    //-----------------------------------------------------------------
    // Public functions - Object/container scanner - may be
    // implemented if endpoint can act as a source
    //-----------------------------------------------------------------
    virtual Error scanObjects(Path &path,
                              const ScanAddObject &callback) noexcept;
    virtual Error commitScan() noexcept;
    virtual Error resetScan() noexcept;

    //-----------------------------------------------------------------
    // Public but private use APIs - used to configure and bind the
    // pipestack and task
    //-----------------------------------------------------------------
    virtual Error bindTask(task::IPipeTaskBase *pTask) noexcept;
    virtual Error getPipeFilters(IPipeFilters &filters) noexcept;
    virtual size_t getNumberFilters() noexcept { return m_numberFilters; }
    virtual Error insertFilter(const Text &filterName,
                               const json::Value &filterConfig);

    //-----------------------------------------------------------------
    // Public functions - Sync Tokens support
    //-----------------------------------------------------------------
    bool isSyncEndpoint() noexcept;
    ErrorOr<SYNC_SCAN_STATE> getSyncState() noexcept;
    Error setSyncState(SYNC_SCAN_STATE state) noexcept;
    Error beginSyncScan(TextView configurationToken) noexcept;
    Error endSyncScan() noexcept;
    ErrorOr<Text> getSyncToken(TextView key) noexcept;
    Error setSyncToken(TextView key, TextView value) noexcept;
    Error isKeyStoreInitialized() const noexcept;
    keystore::KeyStorePtr getKeyStore() const noexcept { return m_keyStore; }
    bool isPipeline() const noexcept { return m_isPipeline; }

    //-------------------------------------------------------------
    // Public function - Permissions support
    //-------------------------------------------------------------
    virtual ErrorOr<std::list<Text>> outputPermissions() noexcept;

    //-----------------------------------------------------------------
    // Our global stack an vector of instance stacks
    //-----------------------------------------------------------------
    ServiceGlobalStack m_globalStack;
    ServiceInstanceStacks m_instanceStacks;

    mutable async::Mutex m_stackLock;

    //-----------------------------------------------------------------
    /// @details
    ///		Where the engine's own trace ids start. The ids below it are
    ///		the server's: it numbers the requests it sends from 1
    ///		(getPipeAs), and the trees the engine starts itself (a
    ///		source's scan, a pipe taken with no id named) are numbered from
    ///		here, so the two never meet. 2^40: far above any count of
    ///		requests, and exact as a JSON number
    //-----------------------------------------------------------------
    static constexpr uint64_t CONST_ENGINE_TRACE_BASE = 1ull << 40;

    //-----------------------------------------------------------------
    /// @details
    ///		Source of the engine's own trace ids - one counter for the
    ///		whole process, so a trace id is unique across every endpoint
    ///		the engine holds and is never reused while the process lives
    //-----------------------------------------------------------------
    static inline std::atomic<uint64_t> s_nextTraceId{CONST_ENGINE_TRACE_BASE};

    //-----------------------------------------------------------------
    // These are valid to be called during beginFilterGlobal and
    // can insert a filters into the pipe stack as it is being
    // initialized
    //-----------------------------------------------------------------
    ptrdiff_t pipeStackIndex = -1;

    //-----------------------------------------------------------------
    /// @details
    ///		The pipe stack we built
    //-----------------------------------------------------------------
    IPipeStack pipeStack;

    //-----------------------------------------------------------------
    /// @details
    ///		This is our connection table of what we need to connect
    //-----------------------------------------------------------------
    std::vector<std::tuple<int, int, std::string>> connections;

    //-----------------------------------------------------------------
    /// @details
    ///		This is our control/invoke table of what we need to connect
    //		for the control/invoke function
    //-----------------------------------------------------------------
    std::vector<std::tuple<int, int, std::string>> controls;

    //-----------------------------------------------------------------
    /// @details
    ///		The head's lifecycle region: the deterministic order in which the
    ///		source-reachable components receive their lifecycle
    ///		(open/closing/close). Each entry is a pipeStack index, ordered
    ///		upstream-first (topological) so a node is flushed/closed only after
    ///		all of its upstream data parents. `bindFilters` binds these onto the
    ///		pipe head: closing/close forward, open reversed. Computed once in
    ///		`buildConnections`; the control roots' regions live in
    ///		`controlLifecycleOrders`.
    //-----------------------------------------------------------------
    std::vector<int> lifecycleOrder;

    //-----------------------------------------------------------------
    /// @details
    ///		Lifecycle regions owned by control roots (invoked nodes). Each
    ///		entry is (rootIndex, the topological order of the nodes that root
    ///		owns). `bindFilters` binds each region's open/closing/close flat
    ///		onto its root's binder - closing/close forward, open reversed -
    ///		exactly as `lifecycleOrder` is bound onto the pipe head, so a
    ///		control node (e.g. tool_pipe) flushes and closes its sub-pipeline
    ///		in dependency order. Regions are disjoint from each other and from
    ///		`lifecycleOrder` (first claim wins: head, then controls-table
    ///		order). Stored as a vector, not a map, so binding iterates in that
    ///		deterministic order. Computed once in `buildConnections`.
    //-----------------------------------------------------------------
    std::vector<std::pair<int, std::vector<int>>> controlLifecycleOrders;

    //-----------------------------------------------------------------
    /// @details
    ///		Our parsed configuration
    //-----------------------------------------------------------------
    IServiceConfig config;

    //-----------------------------------------------------------------
    /// @details
    ///		Our configuration bag passed to/from all filters
    //-----------------------------------------------------------------
    IDict bag;

    //-----------------------------------------------------------------
    /// @details
    ///		Has the logical and physical name of the pipes
    //-----------------------------------------------------------------
    IPipeType pipeType;

    //-----------------------------------------------------------------
    /// @details
    ///		Information about permissions.
    //-----------------------------------------------------------------
    ServiceEndpointWeak endpoint;

    //-----------------------------------------------------------------
    /// @details
    ///		Save the target endpoint - only set by pipeline tasks
    //-----------------------------------------------------------------
    ServiceEndpoint target;

    //-----------------------------------------------------------------
    /// @details
    ///		Information about permissions.
    //-----------------------------------------------------------------
    perms::PermissionInformation permissionInfo;

    //-----------------------------------------------------------------
    /// @details
    ///		These functions are used for selections during a scan
    ///     only applicable on a source endpoint
    //-----------------------------------------------------------------
    ErrorOr<std::vector<Path>> initSelections() noexcept;
    Error deinitSelections() noexcept;
    bool isExcludedByFileName(const Path &path) noexcept;
    bool isIncluded(const Path &path, uint32_t &flags) noexcept;
    uint32_t getSelectionsHash() const noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		Capabilities flags of this endpoint
    //-----------------------------------------------------------------
    uint32_t capabilities = 0;

    //-----------------------------------------------------------------
    /// @details
    ///		Ptr to the selection info (for scan operations)
    //-----------------------------------------------------------------
    file::Selections *m_pSelections = nullptr;

    //-----------------------------------------------------------------
    /// @details
    ///		Has the taskId associated with this endpoint
    //-----------------------------------------------------------------
    std::string taskId = "";

private:
    Error bindFilters(size_t pipeId, ServiceInstanceStack &filters) noexcept;
    Error buildGlobalPipe() noexcept;
    Error buildPipeStack() noexcept;
    Error buildConnections() noexcept;
    Error generatePipelineStack() noexcept;
    ErrorOr<ServicePipe> buildInstancePipe() noexcept;

protected:
    //-----------------------------------------------------------------
    /// @details
    ///		If the pipeline data has the connections member, then we
    ///     use it to build the IEndpoint->connections table so we know
    ///     what to connect, this will be true. If there is no connection
    ///     table, this will be set to false and we will setup all the
    ///     drivers with all the lanes
    //-----------------------------------------------------------------
    bool m_isPipeline = false;

    //-----------------------------------------------------------------
    /// @details
    ///		Sets up the endpoint configuration after construction. Note
    ///		that the endpoint is not opened, nor has it begun yet. It
    ///		is the endpoints opportunity to examine/change any config
    ///		information needed
    //-----------------------------------------------------------------
    virtual Error setConfig(const json::Value &jobConfig,
                            const json::Value &taskConfig,
                            const json::Value &serviceConfig) noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		Opens keystore
    //-----------------------------------------------------------------
    virtual Error openKeyValueStorage() noexcept;

    //-----------------------------------------------------------------
    // If we are only supposed to build the stack, not actually begin it
    //-----------------------------------------------------------------
    bool m_stackOnly = false;

    //-----------------------------------------------------------------
    /// @details
    ///		Set by the build pipe stack - contains the number of
    ///		filters in the stack
    //-----------------------------------------------------------------
    size_t m_numberFilters = 0;

    //-----------------------------------------------------------------
    /// @details
    ///		Point to the controlling job so we an interact with it
    ///		if needed
    //-----------------------------------------------------------------
    task::IPipeTaskBase *m_task = nullptr;

    //-------------------------------------------------------------
    /// @details
    ///		Common key-value storage for the endpoint
    ///		and the pipe filters
    //-------------------------------------------------------------
    keystore::KeyStorePtr m_keyStore;

    //=================================================================
    // Members added after the v3 layout, appended so every member
    // before them keeps its offset. A module built against an
    // older layout is still refused at load (abi.hpp): appending does
    // not keep a derived class's own members where they were
    //=================================================================

    //-----------------------------------------------------------------
    /// @details
    ///		The endpoint's teardown has begun: set by endPipeCalls()
    ///		under m_stackLock, with the thread that set it, and cleared
    ///		only by the next beginEndpoint(). From then on getPipe() is
    ///		refused, and putPipe() too but on that thread
    //-----------------------------------------------------------------
    std::atomic<bool> m_ending{false};
    std::atomic<std::thread::id> m_endingThread{};

    //-----------------------------------------------------------------
    /// @details
    ///		getPipe() and putPipe() calls in progress, counted in by
    ///		admitPipeOp() and out when they return; endPipeCalls() waits
    ///		for them
    //-----------------------------------------------------------------
    std::atomic<int> m_pipeOps{0};
};
}  // namespace rocketride::store
