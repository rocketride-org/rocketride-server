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

namespace rocketride::store {
template <typename T>
using Ptr = std::unique_ptr<T, void (*)(T *)>;

//-------------------------------------------------------------------------
/// @details
///		This function will walk through filter drivers and bind them to
///		each other: the up/down ptrs, then the per-connection data lanes.
///		Lifecycle (open/closing/close) is bound flat onto each region's root
///		in topological order - closing/close upstream-first, open reversed -
///		so a node is flushed/closed only after all of its upstream data
///		parents. The pipe head owns the source region; each control/invoke
///		node (e.g. tool_pipe) owns the sub-pipeline it reaches and drives it
///		through the same flat binding. Any node owned by no region keeps its
///		per-parent lifecycle binding. Called when we create the initial
///		filter stack.
///	@param[in]	pipeId
///		The pipe id this stack belongs to.
///	@param[in]	filters
///		The list of filters to bind; filters[0] is the pipe head.
///	@returns
///		Error
//-------------------------------------------------------------------------
Error IServiceEndpoint::bindFilters(size_t pipeId,
                                    ServiceInstanceStack &filters) noexcept {
    // Get our pipe filter
    ServiceInstance *pPipeFilter = &filters[0];

    // Now, walk through all of our filters and bind the pDown
    for (size_t index = 0; index < filters.size(); index++) {
        ServiceInstance downFilter;

        // Determine the down ptr
        if (index == filters.size() - 1)
            downFilter = nullptr;
        else
            downFilter = filters[index + 1];

        // Grab the index - I can't accout for it, but if we just send index
        // over itself, it gets the filter number + 1
        size_t filterId = index;

        // Bind all the linkages
        filters[index]->bindLinkages(
            pipeId,       // This pipe id
            filterId,     // The relative position in the stack
            downFilter);  // The next one in line
    }

    // If we are not in pipeline mode, or we are not a target
    if (!isPipeline()) return {};

    // Lifecycle (open/closing/close) binding is split in two. A node OWNED by a
    // region - the head's (lifecycleOrder) or a control root's
    // (controlLifecycleOrders) - gets its lifecycle driven flat from that
    // region's root in topological order (the flat binds after this loop). Any
    // node owned by NO region (a subgraph fed by neither the source nor an
    // invoked node) keeps its per-parent binding, without which it could not be
    // opened/closed at all. `owned` is the union of all regions, used to tell
    // the two apart below.
    std::unordered_set<int> owned(lifecycleOrder.begin(), lifecycleOrder.end());
    for (const auto &region : controlLifecycleOrders)
        owned.insert(region.second.begin(), region.second.end());

    // Define a map to track per-parent lifecycle binds (keyed by target)
    std::unordered_map<std::string, bool> boundConnections;
    for (auto &connection : this->connections) {
        // Get the from/to
        auto fromIndex = std::get<0>(connection);
        auto toIndex = std::get<1>(connection);
        auto lane = std::get<2>(connection);

        // If we are binding from the source, we will actually bind
        // to this pipe filter
        ServiceInstance *pFrom;
        if (fromIndex == -1)
            pFrom = pPipeFilter;
        else if (fromIndex < 0 || fromIndex >= filters.size())
            return APERR(Ec::InvalidParam,
                         "Bind to invalid from index: out of range");
        else
            pFrom = &filters[fromIndex];

        ServiceInstance *pTo;
        if (toIndex < 0 || toIndex >= filters.size())
            return APERR(Ec::InvalidParam,
                         "Bind to invalid to index: out of range");
        else
            pTo = &filters[toIndex];

        // Create a key using the target index
        std::string connectionKey = std::to_string(toIndex);

        // Bind the lifecycle lanes under the first parent ONLY for targets no
        // region owns - a region-owned node is driven flat by its root below,
        // so binding it per-parent too would call its lifecycle twice.
        if (owned.find(toIndex) == owned.end() &&
            boundConnections.find(connectionKey) == boundConnections.end()) {
            if (auto ccode = (*pFrom)->binder.bind("open", pTo->get()))
                return ccode;
            if (auto ccode = (*pFrom)->binder.bind("closing", pTo->get()))
                return ccode;
            if (auto ccode = (*pFrom)->binder.bind("close", pTo->get()))
                return ccode;

            // Add the key to the map to prevent re-binding
            boundConnections[connectionKey] = true;
        }

        // Bind the connection
        if (auto ccode = (*pFrom)->binder.bind(lane, pTo->get())) {
            return ccode;
        }
    }

    // Bind one region's lifecycle flat onto its root, in dependency order.
    // closing/close run upstream-first so flush-time output always lands on
    // consumers that have not flushed yet; open runs downstream-first (the
    // reverse) so a node emitting during its open callback reaches consumers
    // that are already open.
    auto bindLifecycle = localfcn(ServiceInstance * pRoot,
                                  const std::vector<int> &order)
                             ->Error {
        for (auto toIndex : order) {
            ServiceInstance *pTo = &filters[toIndex];
            if (auto ccode = (*pRoot)->binder.bind("closing", pTo->get()))
                return ccode;
            if (auto ccode = (*pRoot)->binder.bind("close", pTo->get()))
                return ccode;
        }
        for (auto it = order.rbegin(); it != order.rend(); ++it) {
            ServiceInstance *pTo = &filters[*it];
            if (auto ccode = (*pRoot)->binder.bind("open", pTo->get()))
                return ccode;
        }
        return {};
    };

    // Range-check every index the binds below dereference, up front: the walks
    // index `filters` directly, forwards and reversed, and a check inside one
    // of those loops would silently leave the others covered only by the order
    // they happen to run in.
    auto checkRange = localfcn(int index)->Error {
        if (index < 0 || (size_t)index >= filters.size())
            return APERR(Ec::InvalidParam,
                         "Lifecycle bind to invalid index: out of range");
        return {};
    };
    for (auto toIndex : lifecycleOrder)
        if (auto ccode = checkRange(toIndex)) return ccode;
    for (auto &region : controlLifecycleOrders) {
        if (auto ccode = checkRange(region.first)) return ccode;
        for (auto toIndex : region.second)
            if (auto ccode = checkRange(toIndex)) return ccode;
    }

    // The pipe head drives the source region; each control root drives its own
    // sub-pipeline region.
    if (auto ccode = bindLifecycle(pPipeFilter, lifecycleOrder)) return ccode;
    for (auto &region : controlLifecycleOrders)
        if (auto ccode = bindLifecycle(&filters[region.first], region.second))
            return ccode;

    // Add the control entry points
    for (auto &comp : this->controls) {
        // Get the from/to
        auto fromIndex = std::get<0>(comp);
        auto toIndex = std::get<1>(comp);
        auto classType = std::get<2>(comp);

        // If we are binding from the source, we will actually bind
        // to this pipe filter
        ServiceInstance *pFrom;
        if (fromIndex == -1)
            pFrom = pPipeFilter;
        else if (fromIndex < 0 || fromIndex >= filters.size())
            return APERR(Ec::InvalidParam,
                         "Control to invalid from index: out of range");
        else
            pFrom = &filters[fromIndex];

        ServiceInstance *pTo;
        if (toIndex < 0 || toIndex >= filters.size())
            return APERR(Ec::InvalidParam,
                         "Control to invalid to index: out of range");
        else
            pTo = &filters[toIndex];

        // If it does not exist, add it
        if ((*pFrom)->controller.find(classType) == (*pFrom)->controller.end())
            (*pFrom)->controller[classType] = {};

        // Add this to the list of controls
        (*pFrom)->controller[classType].push_back(toIndex);
    }

    // And done
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Builds the global pipe
//-------------------------------------------------------------------------
Error IServiceEndpoint::buildGlobalPipe() noexcept {
    // Creates the global filter of one pipe stack entry and puts it at the
    // same position of the global stack, so the two stacks stay aligned
    const auto makeGlobal = [this](size_t index) -> Error {
        // Get the filter we are initalizing
        auto &filter = pipeStack[index];

        // Get a shared ptr from it
        auto thisEndpoint = this->endpoint.lock();

        // Create the filter
        auto result = Factory::make<IServiceFilterGlobal>(_location, filter,
                                                          thisEndpoint);
        if (!result) return result.ccode();

        // Release the ptr manually
        thisEndpoint = {};

        // Move it to a shared ptr
        ServiceGlobal global = std::move(*result);

        // Set the self referential weak ptr
        global->global = global;

        // Save it at the filter's position of the global stack
        m_globalStack.insert(m_globalStack.begin() + index, global);
        return {};
    };

    // Create all the global filters
    for (size_t i = 0; i < pipeStack.size(); ++i)
        if (auto ccode = makeGlobal(i)) return ccode;

    // In pipeline mode, validate all the global filters first, in order
    if (config.openMode == OPEN_MODE::PIPELINE) {
        for (auto global : m_globalStack) {
            // If the filter is not valid, stop
            if (auto ccode = global->validateConfig()) return ccode;
        }
    }

    // If we are not in config mode, begin the global filters
    if (config.openMode != OPEN_MODE::CONFIG &&
        config.openMode != OPEN_MODE::PIPELINE_CONFIG) {
        // Init and reset the pipeStackIndex
        util::Guard pipeStackIndexGuard{[this] { pipeStackIndex = 0; },
                                        [this] { pipeStackIndex = -1; }};

        // And then begin the global filters, in order. A filter may add
        // new ones behind itself while it begins (insertFilter): those get
        // their globals created and validated here, aligned with the pipe
        // stack, and are begun next in turn
        for (; static_cast<size_t>(pipeStackIndex) < m_globalStack.size();
             ++pipeStackIndex) {
            const auto begun = pipeStackIndex;
            auto global = m_globalStack[begun];

            // If the beginFilterGlobal has an error, stop
            if (auto ccode = global->beginFilterGlobal()) return ccode;

            // insertFilter moved pipeStackIndex past each filter it added
            for (auto inserted = begun + 1; inserted <= pipeStackIndex;
                 ++inserted) {
                if (auto ccode = makeGlobal(static_cast<size_t>(inserted)))
                    return ccode;

                if (config.openMode == OPEN_MODE::PIPELINE)
                    if (auto ccode = m_globalStack[inserted]->validateConfig())
                        return ccode;
            }

            // Resume at the first added filter, so it is begun in turn
            pipeStackIndex = begun;
        }
    }

    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Builds an instance pipe and returns the vector of filters built
//-------------------------------------------------------------------------
ErrorOr<ServicePipe> IServiceEndpoint::buildInstancePipe() noexcept {
    Error ccode;
    size_t pipeId = 0;

    // Get the instance stack
    ServiceInstanceStack instanceStack;

    // Create the pipe ptr
    ServicePipe pipe = nullptr;

    // Create all the instance filters - call the begin as we go along
    // to allow them to add new drivers along the way
    for (size_t i = 0; i < pipeStack.size(); ++i) {
        // Get the filter we are initalizing
        auto &filter = pipeStack[i];

        // Get the driver in the global stack
        auto &global = m_globalStack[i];

        // Get shared ptrs to our endpoint and global
        auto thisGlobal = global->global.lock();
        auto thisEndpoint = endpoint.lock();

        // Create the filter - if we fail, we have cleanup work to do
        auto result = Factory::make<IServiceFilterInstance>(
            _location, filter, thisEndpoint, thisGlobal, pipe);
        if (!result) {
            ccode = result.ccode();
            break;
        }

        // Get the shared ptr
        ServiceInstance instance = std::move(*result);

        // Save the self referential weak ptr
        instance->instance = instance;

        // If this is the pipe
        if (i == 0) {
            // Try casting it to ServicePipe
            pipe =
                std::dynamic_pointer_cast<IServiceFilterInstancePipe>(instance);

            // If we did not get it, stop
            if (!pipe)
                return APERR(Ec::InvalidParam,
                             "The first filter in the stack must be the pipe");
        }

        // Save it into the pipe
        instance->pipe = pipe;

        // Begin the filter
        if (ccode = instance->beginFilterInstance()) {
            instance = {};
            break;
        }

        // Save it in the pipe stack
        instanceStack.push_back(instance);
    }

    // If we had an error in the pipe, we need to tell all drivers
    // to endFilterInstance so they can cleanup. This is mainly for
    // the parser which hangs on the thread.join if we don't do this
    if (ccode) {
        // Tell the filters to cleanup
        for (auto &filter : instanceStack) {
            // If we have a filter, end it
            if (filter) filter->endFilterInstance();
        }

        // And done
        return ccode;
    }

    _block() {
        // Lock the pipes - we are manipulating the pipe stacks
        util::Guard stackGuard{[&] { m_stackLock.lock(); },
                               [&] { m_stackLock.unlock(); }};

        // The endpoint's teardown began while the stack was built (R351
        // item 2): it is not pushed, so the teardown, which ends what the
        // stacks hold once this getPipe() has counted out, never has a stack
        // pushed under it. Its filters are ended below, outside the lock
        if (!m_ending.load()) {
            // Get the index before pushing
            pipeId = m_instanceStacks.size();

            // Bind the filters. One that fails leaves the stack unpushed,
            // its filters ended below, outside the lock: their ends call
            // into Python (review of 262, item 8). They were never ended
            // before, and the head each one holds kept them all alive
            if (!(ccode = bindFilters(pipeId, instanceStack))) {
                // Get a reference to the head - should be "pipe"
                ServiceInstance &filter = instanceStack[0];
                ServicePipe &pipe = (ServicePipe &)filter;

                // Mark as busy, and count it out (the engine's busy CPU)
                pipe->busy = true;
                busy::pipeBusy();

                // Save it in the pipe stack
                m_instanceStacks.push_back(std::move(instanceStack));

                // Return it
                return pipe;
            }
        }
    }

    for (auto &filter : instanceStack)
        if (filter) filter->endFilterInstance();
    if (ccode) return ccode;
    return APERR(Ec::InvalidCommand,
                 "The endpoint is ending; no pipe is handed out");
}

//-------------------------------------------------------------------------
/// @details
///		Returns the number of pipes
///	@returns
///		ErrorOr<int>
//-------------------------------------------------------------------------
int IServiceEndpoint::getPipeCount() noexcept {
    // Lock the pipes - we are manipulating the pipe stacks
    util::Guard stackGuard{[&] { m_stackLock.lock(); },
                           [&] { m_stackLock.unlock(); }};

    // Return the size of the stacks
    return static_cast<int>(m_instanceStacks.size());
}

//-------------------------------------------------------------------------
/// @details
///		Gets a pipe for the endpoint - the pipe is a stacked set
///		of filters that we can read from/write to. If no pipes
///		are available, one will be created
///		The pipe comes back as a new BINDING stamped with a traceId and a
///		trace level. With traceId 0 it starts a request tree: a fresh,
///		never-reused id from the process-wide counter. With a non-zero
///		traceId it joins that live tree: another slot stamped with THAT
///		SAME id, the tree's trace level, and the depth of the deepest busy
///		pipe holding the id plus one - so a sub-pipeline's trace reaches
///		the caller that caused it and the recursion guard counts the tree.
///	@param[in]	traceLevel
///		The trace level of this binding (ignored when joining a tree)
///	@param[in]	traceId
///		The live tree to join, or 0 to start a new one
///	@returns
///		ErrorOr<ServicePipe>
//-------------------------------------------------------------------------
ErrorOr<ServicePipe> IServiceEndpoint::getPipe(PIPELINE_TRACE_LEVEL traceLevel,
                                               uint64_t traceId) noexcept {
    return bindPipe(traceLevel, traceId, 0);
}

//-------------------------------------------------------------------------
/// @details
///		Gets a pipe that starts a request tree under the id its caller
///		chose. The server numbers the requests it sends (1, 2, 3 ... per
///		engine process), so the owner of a request is known before the
///		request runs and every event the pipe emits carries a number the
///		server already holds.
///	@param[in]	traceLevel
///		The trace level of this binding
///	@param[in]	newTraceId
///		The new tree's id: not 0, below CONST_ENGINE_TRACE_BASE (the
///		engine's own ids start there), and held by no busy pipe
///	@returns
///		ErrorOr<ServicePipe>
//-------------------------------------------------------------------------
ErrorOr<ServicePipe> IServiceEndpoint::getPipeAs(
    PIPELINE_TRACE_LEVEL traceLevel, uint64_t newTraceId) noexcept {
    if (!newTraceId || newTraceId >= CONST_ENGINE_TRACE_BASE)
        return APERR(Ec::InvalidParam,
                     "A request's trace id is 1 or above and below the "
                     "engine's own ids",
                     newTraceId);
    return bindPipe(traceLevel, 0, newTraceId);
}

//-------------------------------------------------------------------------
/// @details
///		The one implementation of getPipe and getPipeAs.
///	@param[in]	traceLevel
///		The trace level of this binding (ignored when joining a tree)
///	@param[in]	traceId
///		The live tree to join, or 0 to start a new one
///	@param[in]	newTraceId
///		With traceId 0: the id the new tree starts under, or 0 for the
///		engine's own next id
///	@returns
///		ErrorOr<ServicePipe>
//-------------------------------------------------------------------------
ErrorOr<ServicePipe> IServiceEndpoint::bindPipe(PIPELINE_TRACE_LEVEL traceLevel,
                                                uint64_t traceId,
                                                uint64_t newTraceId) noexcept {
    // Counted in until it returns, or refused once the endpoint's teardown
    // has begun: the teardown waits for every getPipe() in
    // progress before it ends a stack or a global, so a pipe is never built
    // from globals being freed, pushed while the stacks are taken down, or
    // stamped (closing cleared) after the teardown marked it closing
    if (auto ccode = admitPipeOp(false)) return ccode;
    util::Guard pipeOp{[] {}, [&] { m_pipeOps.fetch_sub(1); }};

    // Read AFTER the call is admitted, not before. The teardown writes
    // config.openMode after endPipeCalls and outside m_stackLock, so a read
    // ahead of the admission races it: this call could see the endpoint open,
    // then be admitted into a teardown that had already closed it. Once
    // admitted, the teardown waits for this call before it writes
    if (config.openMode == OPEN_MODE::NONE)
        return APERR(Ec::InvalidCommand,
                     "The endpoint is not open during call to getPipe");

    // The pipe gate may refuse the pipe
    if (pipeGate)
        if (auto ccode = pipeGate()) return ccode;

    // What the new binding inherits - the requested level and depth zero
    // for a new tree, unless a traceId is named: then the tree's level and
    // the depth of its deepest busy pipe plus one, so the recursion guard
    // counts the whole TREE (a node opening a sub-pipe that opens the node
    // again...) and not each pipe alone
    int bindDepth = 0;

    // Stamps the binding onto a pipe that is busy for us. Runs UNDER
    // m_stackLock: the tree lookup below reads these fields of every busy
    // pipe under the same lock, so a pipe is never visible as busy with the
    // previous holder's id. A new tree's id is the one its caller named
    // (getPipeAs), else minted from the process-wide counter; neither comes
    // back, the slot (pipeId) does
    auto stamp = [&](ServicePipe &bound) noexcept {
        bound->traceId =
            traceId      ? traceId
            : newTraceId ? newTraceId
                         : s_nextTraceId.fetch_add(1,
                                                   std::memory_order_relaxed);
        bound->traceLevel = traceLevel;
        bound->bindDepth = bindDepth;

        // A cancel belongs to the request that asked for it, never to the
        // next holder of the slot, and so does the close pass's mark
        bound->resetRequestState();

        // A new binding: every instance of the chain is constructed again
        // on its first touch under this generation (plan 4.1 rule 2); a
        // node's handle of it may call in again
        ++bound->generation;
        bound->closing = false;
        bound->endingGeneration = 0;
    };

    // Find a pipe
    _block() {
        // Lock the pipes - we are manipulating the pipe stacks
        util::Guard stackGuard{[&] { m_stackLock.lock(); },
                               [&] { m_stackLock.unlock(); }};

        // Looked at again under the lock the teardown sets it under: a free
        // pipe is never handed out once the teardown has begun
        if (m_ending.load())
            return APERR(Ec::InvalidCommand,
                         "The endpoint is ending; no pipe is handed out");

        // A named tree must be live on this endpoint: take its level from
        // the deepest busy pipe holding the id
        if (traceId) {
            bool found = false;
            for (auto &stack : m_instanceStacks) {
                ServicePipe &holder = (ServicePipe &)stack[0];
                if (!holder->busy || holder->traceId != traceId) continue;
                int depth = holder->bindDepth.load() + 1;
                if (found && depth <= bindDepth) continue;
                traceLevel = holder->traceLevel;
                bindDepth = depth;
                found = true;
            }
            if (!found)
                return APERR(Ec::NotFound, "Trace is not live", traceId);

            // Refuse the join BEFORE a pipe (a whole filter stack) is
            // built or handed out for it: the tree is already at the limit
            if (bindDepth > filter::pipe::CONST_MAX_BIND_DEPTH)
                return APERR(Ec::Recursion,
                             "Pipeline binding depth exceeded",
                             filter::pipe::CONST_MAX_BIND_DEPTH,
                             "joining trace", traceId);
        }

        // A tree started under a named id: no busy pipe holds that id, so
        // two requests never share one (the caller numbers each once)
        if (newTraceId) {
            for (auto &stack : m_instanceStacks) {
                ServicePipe &holder = (ServicePipe &)stack[0];
                if (holder->busy && holder->traceId == newTraceId)
                    return APERR(Ec::InvalidParam,
                                 "The trace id is in use by a live request",
                                 newTraceId);
            }
        }

        // Loop through them
        for (int i = 0; i < m_instanceStacks.size(); i++) {
            // Get this stack
            auto &stack = m_instanceStacks[i];

            // Get a reference to the head - should be "pipe"
            ServiceInstance &filter = stack[0];
            ServicePipe &pipe = (ServicePipe &)filter;

            // If it is busy, skip it
            if (pipe->busy) continue;

            // Mark as busy and bind it before anyone else can see it busy;
            // count it out (the engine's busy CPU)
            pipe->busy = true;
            busy::pipeBusy();
            stamp(pipe);

            // Return the bound pipe
            return pipe;
        }
    }

    // We don't have any available pipes, create one - it comes back busy
    auto result = buildInstancePipe();

    // If we got an error
    if (!result) return result.ccode();

    // Bind it under the same lock the tree lookup takes. A teardown that
    // began since the push has marked it closing and ends it: it is not
    // stamped (which would clear that mark) nor handed out
    _block() {
        util::Guard stackGuard{[&] { m_stackLock.lock(); },
                               [&] { m_stackLock.unlock(); }};
        if (m_ending.load())
            return APERR(Ec::InvalidCommand,
                         "The endpoint is ending; no pipe is handed out");
        stamp(*result);
    }

    // Return the bound pipe
    return *result;
}

//-------------------------------------------------------------------------
/// @details
///		Gets a pipe bound at the endpoint's default trace level - the
///		task file's pipelineTraceLevel. This is the binding C++-driven
///		work (sources, scans) takes.
///	@returns
///		ErrorOr<ServicePipe>
//-------------------------------------------------------------------------
ErrorOr<ServicePipe> IServiceEndpoint::getPipe() noexcept {
    return getPipe(config.pipelineTraceLevel);
}

//-------------------------------------------------------------------------
/// @details
///		Releases a pipe back to the endpoint. This is called after
///		the operation on a specific object has completed and will
///		be returned to the queue for re-use
///	@param[in]	pipe
///		Reference to the pipe to release
///	@returns
///		Error
//-------------------------------------------------------------------------
Error IServiceEndpoint::putPipe(ServicePipe &pipe) noexcept {
    // This endpoint's own mode: the pipe's endpoint member is reset by the
    // teardown (endFilterInstance), and a put racing it read it null
    if (config.openMode == OPEN_MODE::NONE)
        return APERR(Ec::InvalidCommand,
                     "The endpoint is not open during call to putPipe");

    // Counted in until it returns, or refused once the endpoint's teardown
    // has begun, but on the thread ending it: the teardown
    // waits for every put in progress before it ends a stack or a global, so
    // a put's endInstance pass never runs on filters, or releases a slot of
    // a global (releaseBinding -> endBinding -> releaseSlot), the teardown
    // has freed. The teardown ends every binding a refused put would have
    if (auto ccode = admitPipeOp(true)) return ccode;
    util::Guard pipeOp{[] {}, [&] { m_pipeOps.fetch_sub(1); }};

    // This thread ends the binding from here until the put returns: its
    // close of an object still open, its endInstance pass and what that pass
    // writes on into the next node are the end's own calls (a Python put has
    // already claimed the binding, which refuses every other driver). Only
    // while the put runs: once it returns, a handle of this binding is
    // refused on this thread as on any other (EndingScope)
    EndingScope endingScope{pipe.get(), pipe->generation.load()};

    // If the caller forgot to close the entry, do so now
    if (pipe->currentEntry) {
        // Hold the object itself, not the member: close clears the member,
        // and a reference to it would be null when the close fails
        Entry *object = pipe->currentEntry;

        // Close it and save the error, unless the object already carries
        // one (a cancelled request's close fails it first): the first
        // error stands
        if (auto ccode = pipe->close())
            if (!object->objectFailed()) object->completionCode(ccode);
    }

    // Calls a node's handle started on another thread during this binding
    // (a worker, a library's callback) are waited for, a bounded time,
    // twice: here (and again once the binding is marked ending, below), so
    // no node's endInstance runs while such a call is inside the chain,
    // and after the endInstance pass, for the calls admitted
    // meanwhile. All share one 5 s budget, so
    // putPipe() stays bounded as it was. A call that cannot finish meanwhile
    // (one waiting on this thread) is let be, and reported; after the pass
    // it keeps the pipe out of the pool until it ends
    const auto until =
        std::chrono::steady_clock::now() + std::chrono::seconds(5);
    const auto waitForCalls = [&](const char *when) noexcept {
        while (pipe->inflight.load() > 0) {
            if (std::chrono::steady_clock::now() >= until) {
                LOG(Always,
                    "putPipe: a call into the pipe's instances from "
                    "another thread did not finish in 5 seconds",
                    when);
                return false;
            }
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
        return true;
    };
    const bool drained =
        waitForCalls("before the endInstance pass; the pass runs with it");
    if (putPipeBeforeMark) putPipeBeforeMark(pipe);

    // From here only this thread binds a node into the binding: a
    // node's endInstance may write on into the next node, which binds it
    // then; another thread's call is refused before it constructs a node
    // the pass has already passed
    const uint64_t ending = pipe->generation.load();
    pipe->endingThread = std::this_thread::get_id();
    pipe->endingGeneration = ending;

    // A call counted in after the wait's last look, before the mark, may
    // have read no mark yet, and bind a node once the pass has passed it,
    // leaving it bound into the next caller's binding. The
    // mark comes after the call's count in that case, so the call is seen
    // in flight here and waited for: it binds, and ends, before the pass.
    // A call that looks after the mark is refused. Skipped once the budget
    // is spent: the pass runs with the calls still in flight, as above
    if (drained)
        waitForCalls("after the mark, before the endInstance pass; the pass "
                     "runs with it");

    // End the binding on every instance of the chain BEFORE the slot can
    // be handed out again (plan 4.1 rule 2): endInstance() runs and the
    // per-binding state is dropped. This calls into Python, so it runs
    // on a copy of the stack outside the stack lock; every instance gets
    // its turn and the first failure is reported after the last one
    Error ccode;
    ServiceInstanceStack instances;
    _block() {
        util::Guard stackGuard{[&] { m_stackLock.lock(); },
                               [&] { m_stackLock.unlock(); }};
        if (pipe->pipeId < m_instanceStacks.size())
            instances = m_instanceStacks[pipe->pipeId];
    }
    // The pass is the request's own work: a node's endInstance may
    // still reach its provider (a last upload, a flush), and the C++ egress
    // clients name the binding current on this thread, so the pass runs
    // inside the request's binding, as its calls did (Binder::callMethods),
    // never as the explicit none. setBinding({}) below ends it for the slot
    _block() {
        const auto binding = pipe->binding();
        egress::BindingScope teardown{binding};
        for (auto &instance : instances) {
            auto rc = instance->releaseBinding();

            // Still being built on another thread (releaseBinding gave it
            // its ReleaseWait): not ended under the build, and not left
            // bound for the next request either. Recorded on the pipe, with
            // the request's binding its end runs in, and the pipe is
            // kept back until the pipe's last call has ended and ended it
            // (third round, item 2)
            if (rc && rc.code() == Ec::Timeout && instance->isBound()) {
                pipe->deferEnd(instance, ending, binding);
                continue;
            }
            if (rc && !ccode) ccode = rc;
        }
    }

    // The caller context dies with the binding - and with it the key that
    // says which IGlobal its nodes run on, through the one door that moves
    // the two together. A pooled pipe taken again for work with NO caller
    // would otherwise keep this caller's key and bind their IGlobal
    _block() {
        rocketride::python::LockPython lock;

        pipe->clearCaller();
        // Release any Entry retained across a failed write/open where cb_close
        // never ran, so pooled pipes neither hold stale Entries nor drop them
        // without the GIL during teardown (R15-C11-01-b1, R08-C11-06-b1)
        pipe->pyCurrentEntry = {};
        for (auto &inst : instances)
            if (inst) inst->pyCurrentEntry = {};
    }

    // And its binding: a call a node's handle still makes from
    // another thread names no binding, so the proxy reads it as
    // engine-level work, never as this request's
    pipe->setBinding({});

    // A call a node's handle started on another thread during this binding
    // finishes before the pipe can serve another binding: new calls
    // are refused from here, and those in flight are waited for
    pipe->closing = true;
    const bool settled = waitForCalls(
        "after the endInstance pass; the pipe is quarantined until it ends");
    if (!settled || pipe->hasUnended()) {
        // A call still inside the chain keeps the pipe: it stays
        // busy, so the next getPipe() takes another or builds one, and the
        // last call to end gives it back (BoundCall). One that ended since
        // the wait gave up found no mark yet: looked at again, it is given
        // back here, once, whoever takes the mark. The mark is this
        // binding's generation. A binding the pass could not
        // end keeps it back the same way (third round, item 2)
        pipe->quarantinedGeneration = ending;
        if (!pipe->takeQuarantine()) return ccode;
    }

    // Given back here: what the pass could not end is ended first. One whose
    // build is still not done (a driver no call count sees) is logged and
    // left, and the slot's next binding ends it on its first touch
    if (auto rc = pipe->endUnended(); rc && !ccode) ccode = rc;
    releasePipe(pipe);
    return ccode;
}

//-------------------------------------------------------------------------
/// @details
///		Mark a pipe free: getPipe() may hand it out again
///	@param[in]	pipe
///		The pipe
//-------------------------------------------------------------------------
void IServiceEndpoint::releasePipe(const ServicePipe &pipe) noexcept {
    // Lock the pipes - we probably don't have to lock here, but do so just
    // in case
    util::Guard stackGuard{[&] { m_stackLock.lock(); },
                           [&] { m_stackLock.unlock(); }};

    // Mark as not busy, and count it back in: every pipe returns here, one
    // the idle reap returned, a cancelled request's or a quarantined one
    // included
    if (pipe->busy) busy::pipeIdle();
    pipe->busy = false;
}

//-------------------------------------------------------------------------
/// @details
///		The last call out of a pipe (BoundCall's count-out) gives it back
///		if putPipe() quarantined it: the mark is taken (once,
///		whoever takes it: takeQuarantine), what the pass could not end is
///		ended (third round, item 2), and the pipe is marked free. Counted
///		on m_pipeOps from before the mark is taken until the pipe is free:
///		once the mark is gone, endPipeCalls() still sees this count and
///		waits, so the endpoint's teardown never ends a stack while this
///		still ends a binding on it (review of #3750: the mark was the only
///		thing waited for, and it is taken first). Never refused, the
///		ending mark notwithstanding: it finishes a put that began earlier
///	@param[in]	pipe
///		The pipe the last call counted out of
//-------------------------------------------------------------------------
void IServiceEndpoint::givePipeBack(const ServicePipe &pipe) noexcept {
    m_pipeOps.fetch_add(1);
    util::Guard pipeOp{[] {}, [&] { m_pipeOps.fetch_sub(1); }};
    if (!pipe->takeQuarantine()) return;
    pipe->endUnended();
    releasePipe(pipe);
}

//-------------------------------------------------------------------------
/// @details
///		Before the endpoint's teardown: refuse every new
///		call a node's handle makes into a pipe's instances, and wait for
///		those in flight, and for the quarantine the last of them gives
///		back, a bounded time (5 s, as putPipe()). The closing mark comes
///		before the look at the count, as in putPipe(): a call counts
///		itself in, then checks the mark, so it is refused or seen here.
///		The quarantine is waited for too, since its last call gives the
///		pipe back after its count is zero; and that give-back itself
///		(givePipeBack: it ends what the pass could not, then frees the
///		pipe), counted on m_pipeOps across the taking of the mark
///
///		The getPipe() and putPipe() calls in progress are waited for first,
///		in the same budget: a Python holder's runs with the
///		GIL released on its own thread (data_conn's request threads, a
///		node's worker), so one can be in progress when the task ends. The
///		ending mark, set under the stack lock with the closing marks,
///		refuses every later one (a put on this thread excepted: a node's
///		endInstance in the teardown putting back a sub-pipe it held). Once
///		set it stays set (until the next beginEndpoint), so the end can
///		be called again: a later call waits again and finishes what an
///		earlier one left whole
///	@returns
///		true when no call is in flight; false when one is still running,
///		and nothing of the endpoint may be ended under it
//-------------------------------------------------------------------------
bool IServiceEndpoint::endPipeCalls() noexcept {
    // The head of every stack, marked closing under the stack lock, with the
    // ending mark that admitPipeOp() reads under the same lock
    std::vector<ServicePipe> pipes;
    _block() {
        util::Guard stackGuard{[&] { m_stackLock.lock(); },
                               [&] { m_stackLock.unlock(); }};
        m_endingThread = std::this_thread::get_id();
        m_ending = true;
        for (auto &stack : m_instanceStacks) {
            if (stack.empty() || !stack[0]) continue;
            auto pipe =
                std::static_pointer_cast<IServiceFilterInstancePipe>(stack[0]);
            pipe->closing = true;
            pipes.push_back(std::move(pipe));
        }
    }

    // The getPipe() and putPipe() calls admitted before the mark, then the
    // calls into the pipes, all of them in one 5 s budget. The pipe calls
    // after the pipe operations: a put in progress may still quarantine.
    // Waited for with the GIL let go when this thread holds it (the
    // endpoint's destructor, run by Python dropping its last reference):
    // what is waited for runs Python, and would only ever time out
    const auto until =
        std::chrono::steady_clock::now() + endWait;
    std::optional<rocketride::python::UnlockPython> unlocked;
    if (Py_IsInitialized() && PyGILState_Check()) unlocked.emplace();
    while (m_pipeOps.load() > 0) {
        if (std::chrono::steady_clock::now() >= until) {
            LOG(Always, "endEndpoint: endpoint", config.logicalType, ":",
                m_pipeOps.load(),
                "getPipe or putPipe calls from another thread did not finish "
                "in 5 seconds; the endpoint is left whole for them and is "
                "not freed");
            return false;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    // A count-out giving a pipe back (givePipeBack) is counted on m_pipeOps
    // before it takes the mark, and until the pipe is free: a mark seen
    // taken here is seen with that count, so the end waits for what the
    // count-out still ends (review of #3750)
    for (auto &pipe : pipes) {
        while (pipe->inflight.load() > 0 ||
               pipe->quarantinedGeneration.load() != 0 ||
               m_pipeOps.load() > 0) {
            if (std::chrono::steady_clock::now() >= until) {
                // Named by what names them in the other logs: the
                // endpoint's logical type, the pipe's slot and the binding
                // generation (the quarantined one, 0 for none); no value
                // of the call's
                LOG(Always, "endEndpoint: endpoint", config.logicalType,
                    "pipe", pipe->pipeId, "generation",
                    pipe->generation.load(), "quarantined generation",
                    pipe->quarantinedGeneration.load(),
                    ": a call into the pipe's instances from another thread "
                    "did not finish in 5 seconds; the endpoint is left whole "
                    "for it and is not freed");
                return false;
            }
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
    }
    return true;
}

//-------------------------------------------------------------------------
/// @details
///		Count a getPipe() or putPipe() in (m_pipeOps), under the stack lock
///		the ending mark is set under, so either it is counted before the
///		mark and endPipeCalls() waits for it, or it sees the mark and is
///		refused. A put on the thread ending the endpoint is
///		counted in even then: it is a node's endInstance in the teardown
///		putting back a sub-pipe it held, and nothing waits for it
///	@param[in]	put
///		true for putPipe(), false for getPipe()
///	@returns
///		Error, when refused; the caller counts itself out when it returns
//-------------------------------------------------------------------------
Error IServiceEndpoint::admitPipeOp(bool put) noexcept {
    util::Guard stackGuard{[&] { m_stackLock.lock(); },
                           [&] { m_stackLock.unlock(); }};
    if (m_ending.load() &&
        !(put && m_endingThread.load() == std::this_thread::get_id()))
        return APERR(Ec::InvalidCommand,
                     put ? "The endpoint is ending; the pipe is not put back "
                           "(the end ends its binding)"
                         : "The endpoint is ending; no pipe is handed out");
    m_pipeOps.fetch_add(1);
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		One filter of a pipe's stack, copied out under the stack lock
///		(review of 262, item 1). A control and getControllerNodeIds index
///		the stacks from a node's call while a getPipe() on another thread,
///		every pipe busy, pushes a stack under this lock: the push can move
///		the outer vector, and an unlocked index read the freed buffer. The
///		copy holds the filter for the caller, so nothing it reads is freed
///		under it either. Taken with the GIL held by those callers; nothing
///		takes the GIL under this lock
///	@param[in]	pipeId
///		The pipe's slot
///	@param[in]	index
///		The filter's place in the slot's stack
///	@returns
///		The filter, or none if there is no such slot or place
//-------------------------------------------------------------------------
ServiceInstance IServiceEndpoint::stackFilter(size_t pipeId,
                                              size_t index) noexcept {
    util::Guard stackGuard{[&] { m_stackLock.lock(); },
                           [&] { m_stackLock.unlock(); }};
    if (pipeId >= m_instanceStacks.size()) return {};
    const auto &stack = m_instanceStacks[pipeId];
    return index < stack.size() ? stack[index] : ServiceInstance{};
}

}  // namespace rocketride::store
