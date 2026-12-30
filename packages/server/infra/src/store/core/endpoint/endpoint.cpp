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
//-------------------------------------------------------------------------
/// @details
///		Destructor - ends the endpoint
//-------------------------------------------------------------------------
IServiceEndpoint::~IServiceEndpoint() {
    LOGPIPE();

    // Stop
    endEndpoint();
};

//-------------------------------------------------------------------------
/// @details
///		Sets up the endpoint
///	@param[in]	openMode
///		The open mode. Will be either READ or WRITE
///	@returns
///		Error
//-------------------------------------------------------------------------
Error IServiceEndpoint::beginEndpoint(OPEN_MODE _openMode) noexcept {
    Error ccode;

    LOGPIPE();

    // Should not be opened
    if (config.openMode != OPEN_MODE::NONE)
        return APERR(Ec::InvalidCommand, "Endpoint already open");

    // A new open: an earlier end's ending mark refuses nothing of it (an end
    // that left the endpoint whole kept it open, and was refused above)
    m_ending = false;

    // Set/reset open mode
    util::Guard pipes{[&] { config.openMode = _openMode; },
                      [&] {
                          if (ccode) config.openMode = OPEN_MODE::NONE;
                      }};

    // Get the pipe stack to create
    if (ccode = buildPipeStack()) return ccode;

    // If we are actually starting the endpoint, we need to build
    // the global pipe and the connectoions
    if (!this->m_stackOnly) {
        // Build the global pipe
        if (ccode = buildGlobalPipe()) return ccode;

        // We have now finalized all of our stack components, so we
        // can build the connection list
        if (ccode = buildConnections()) return ccode;
    }

    // And done
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Sets up the endpoint
///	@param[in]	openMode
///		The open mode. Will be either READ or WRITE
///	@returns
///		Error
//-------------------------------------------------------------------------
Error IServiceEndpoint::signal(const Text &signal,
                               json::Value &param) noexcept {
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Destructs or ends the endpoint access
///	@returns
///		Error
//-------------------------------------------------------------------------
Error IServiceEndpoint::endEndpoint() noexcept {
    Error ccode;

    LOGPIPE();

    // A call a node's handle made into a pipe's instances and that has not
    // ended (a worker's, or the late call a quarantined pipe waits for,
    // R351) runs inside the chain's filters: it reads their pipe, pDown and
    // endpoint, and the binder reaches the filters after the one it called
    // by raw pointer. Ending the stacks under it reset those members under
    // the call and freed the filters it was inside. So new
    // calls are refused from here (closing: a call either sees it, or is
    // seen in flight below, the order putPipe() uses), and those in flight
    // are waited for, a bounded time, with the quarantine their last one
    // gives back. One still running then keeps the endpoint whole: no stack
    // and no global is ended, and none is freed, since the filters hold the
    // endpoint. A leak, where ending them under it is a crash; returned as
    // this end's error. The ending mark stays set, so nothing
    // more is handed out or put back, and a later endEndpoint() waits again
    // and finishes (the filters hold the endpoint, so its destructor does
    // not run meanwhile). The open mode is kept for that end, which reads it
    // to choose how the globals are ended. Nothing ends it from the
    // late call's own count-out: that runs on the node's worker, inside a
    // Python call with the GIL held, and the teardown runs the nodes'
    // endInstance and endGlobal, which stop and join their workers: the
    // worker would wait on itself. The engine is a process per task, so a
    // leak left by a call that never ends goes with the process
    if (!endPipeCalls())
        return APERR(Ec::Timeout,
                     "The endpoint was not ended: a call into its pipes from "
                     "another thread did not finish in 5 seconds; it is left "
                     "whole for it",
                     config.logicalType);

    // Clear our selection info, and the target (if any): only once nothing
    // runs inside the endpoint, so an end that leaves it whole leaves these
    // too, and nothing reads the target while it is written (review of 262,
    // item 7)
    deinitSelections();
    target = {};

    // Destroy all the instance pipes and their filters we created, even if
    // we are not open. Taken from the endpoint under the stack lock (R351
    // item 2): no getPipe() or putPipe() runs now (endPipeCalls waited for
    // them, and refuses new ones), and a late call's releasePipe() takes the
    // same lock. Ended outside it: the filters' ends call into Python
    ServiceInstanceStacks instanceStacks;
    _block() {
        util::Guard stackGuard{[&] { m_stackLock.lock(); },
                               [&] { m_stackLock.unlock(); }};

        // A pipe still out (a put refused once the end began, a pipe built
        // for a get the end refused, a holder that never put it back) is
        // counted back in, so the engine's busy CPU window, which CPU
        // metering bills (busy_cpu_ms), closes with it (review of 262
        // item 9): left out, it stayed open for the life of the process
        for (auto &stack : m_instanceStacks) {
            if (stack.empty() || !stack[0]) continue;
            auto &pipe = (ServicePipe &)stack[0];
            releasePipe(pipe);
        }
        instanceStacks.swap(m_instanceStacks);
    }
    while (!instanceStacks.empty()) {
        // Get the last stack
        auto instanceStack = std::move(instanceStacks.back());
        instanceStacks.pop_back();

        // This thread ends the binding the stack's pipe still holds: a node's
        // endInstance run by its filter's end may use its own handle, and is
        // admitted, though the pipe is marked closing and counted back in
        // (EndingScope). The pipe IS read here (its generation), so the cast
        // must be sound, and it is: element 0 of an instance stack is the
        // pipe by construction, which buildInstancePipe() and getPipe() in
        // endpoint.pipes.cpp also rely on, taking a stack's pipe as its
        // element 0. The stack holds the pipe alive while it is read and its
        // filters end
        const IServiceFilterInstancePipe *head =
            !instanceStack.empty() && instanceStack.front()
                ? static_cast<const IServiceFilterInstancePipe *>(
                      instanceStack.front().get())
                : nullptr;
        EndingScope ending{head, head ? head->generation.load() : 0};

        // For each filter in this instance stack
        while (!instanceStack.empty()) {
            // Get the last filter
            auto filter = std::move(instanceStack.back());
            instanceStack.pop_back();

            // Tell the filter to end
            ccode = filter->endFilterInstance() || ccode;
        }
    }

    // Destroy all the globals, even if we are not open
    while (!m_globalStack.empty()) {
        // Get the last filter
        auto filter = std::move(m_globalStack.back());
        m_globalStack.pop_back();

        // Close it if we are not in config mode
        if (config.openMode != OPEN_MODE::CONFIG &&
            config.openMode != OPEN_MODE::PIPELINE_CONFIG) {
            ccode = filter->endFilterGlobal() || ccode;
        }
    }

    // End it
    config.openMode = OPEN_MODE::NONE;
    return ccode;
}

//-------------------------------------------------------------------------
/// @details
///		End the endpoint as a task's owner does (review of 262, item 2).
///		An end that a call into the pipes from another thread left whole
///		(Ec::Timeout, the endpoint still open: endPipeCalls gave up after
///		its 5 s) is run again, up to endRetries more times, each waiting
///		another 5 s for the call: once it counts out, the end finishes and
///		the node's endEndpoint, every endInstance and every endGlobal run.
///		Before, the owner logged the error and dropped its reference, and
///		since the filters hold the endpoint, none of them ever ran. Bounded
///		(30 s in all), so the task still ends: a call that never ends leaves
///		the endpoint whole, logged, and the process's exit (one process per
///		task) is the last backstop. Any other error is returned at once
///	@returns
///		Error
//-------------------------------------------------------------------------
Error IServiceEndpoint::endEndpointRetrying() noexcept {
    const auto leftWhole = [this](const Error &ccode) {
        return ccode && ccode.code() == Ec::Timeout &&
               config.openMode != OPEN_MODE::NONE;
    };

    auto ccode = endEndpoint();
    for (int retry = 1; retry <= endRetries && leftWhole(ccode); retry++) {
        LOG(Always, "endEndpoint: endpoint", config.logicalType,
            "is left whole for a call still in flight; ending it again,",
            retry, "of", endRetries);
        ccode = endEndpoint();
    }
    if (leftWhole(ccode))
        LOG(Always, "endEndpoint: endpoint", config.logicalType,
            "is still left whole after", endRetries,
            "retries; it is not ended, and goes with the process");
    return ccode;
}

//-------------------------------------------------------------------------
/// @details
///		Static function to easily get the major type of the endpoint
///	@param[in]	serviceSection
///		The service section
///	@returns
///		Error
//-------------------------------------------------------------------------
ErrorOr<Text> IServiceEndpoint::getLogicalType(
    const json::Value &serviceConfig) noexcept {
    // Look up the type
    Text type = serviceConfig.lookup<iText>("type").lowerCase();

    // Split off the :// if it is there
    const auto parsed = type.split(':');

    // Prevent a crash
    if (parsed.size() < 1)
        return APERR(Ec::InvalidCommand, "Endpoint type not specified");

    // Return the type without the ://
    return parsed[0];
}

//-------------------------------------------------------------------------
/// @details
///		Gets the physical node type. For example, given ms-ondrive,
///		this returns python, or given filesys, it will return filesys
///	@param[in]	serviceConfig
///		The service section
//-------------------------------------------------------------------------
ErrorOr<Text> IServiceEndpoint::getPhysicalType(
    const json::Value &serviceConfig) noexcept {
    // Get the type specified
    auto type = IServiceEndpoint::getLogicalType(serviceConfig);
    if (!type) return type.ccode();

    // Get our service definition if we have one, if we don't just
    // return the logical type
    auto service = IServices::getServiceDefinition(*type);
    if (!service) return service.ccode();

    // Return the physical type
    return (*service)->physicalType;
}

//-------------------------------------------------------------------------
/// @details
///		Static function to easily create an endpoint
/// @param[in]	endpointMode
///		The mode of the endpoint
///	@param[in]	param
///		The parameters for the endpoint
//-------------------------------------------------------------------------
ErrorOr<ServiceEndpoint> IServiceEndpoint::getEndpoint(
    ENDPOINT_MODE endpointMode, ENDPOINT_PARAM &param) noexcept {
    // If there is no service config
    auto defaultServiceConfig = json::Value();

    // Based on the mode
    switch (endpointMode) {
        case ENDPOINT_MODE::SOURCE: {
            // We need a source endpoint - generate it
            defaultServiceConfig = R"(
                        {
                            "key": "rocketride.null://*",
                            "name": "Null endpoint",
                            "type": "rocketride.null",
                            "mode": "source",
                            "parameters": {}
                        }
                    )"_json;
            break;
        }

        case ENDPOINT_MODE::TARGET: {
            // We need a target endpoint - generate it
            defaultServiceConfig = R"(
                        {
                            "key": "rocketride.null://*",
                            "name": "Null endpoint",
                            "type": "rocketride.null",
                            "mode": "target",
                            "parameters": {}
                        }
                    )"_json;
        }
    }

    // Check the job config
    if (!param.jobConfig.has_value() || param.jobConfig.value().get().isNull())
        return APERR(Ec::InvalidCommand, "Job configuration is required");

    // Get the job config
    auto jobConfig = param.jobConfig.value().get();
    if (!jobConfig.isObject() || !jobConfig.isMember("taskId") ||
        !jobConfig["taskId"].isString())
        return APERR(Ec::InvalidCommand,
                     "taskId is required in your job configuration");

    // Get the task id
    auto taskId = jobConfig["taskId"].asString();

    // If there is no service config, use the null endpoint
    // Null is also a value, check for null explicitly
    if (!param.serviceConfig.has_value() ||
        param.serviceConfig.value().get().isNull())
        param.serviceConfig = defaultServiceConfig;

    // Get the type specified
    auto logicalType = IServiceEndpoint::getLogicalType(*param.serviceConfig);
    if (!logicalType) return logicalType.ccode();

    // Get the type specified
    auto physicalType = IServiceEndpoint::getPhysicalType(*param.serviceConfig);
    if (!physicalType) return physicalType.ccode();

    // Setup the pipe info
    IPipeType pipe{*logicalType, *logicalType, *physicalType};

    // Make the endpoint
    auto result = Factory::make<IServiceEndpoint>(_location, pipe);
    if (!result) return result.ccode();

    // Move it to a shared ptr
    ServiceEndpoint endpoint = std::move(*result);

    // Set the taskId
    endpoint->taskId = taskId;

    // Set the self referential weak ptr
    endpoint->endpoint = endpoint;

    // Save the endpoint mode
    endpoint->config.endpointMode = endpointMode;

    // Get our service definition if we have one, if we don't just
    // return the logical type
    auto service = IServices::getServiceDefinition(*logicalType);
    if (!service) return service.ccode();

    // Save the capabilities
    endpoint->capabilities = (*service)->capabilities;

    // Decode everything
    if (auto ccode = endpoint->setConfig(*param.jobConfig, *param.taskConfig,
                                         *param.serviceConfig))
        return ccode;

    // Save the request to the get pipe stack only - not begin it
    endpoint->m_stackOnly = param.stackOnly;

    // If an open mode was specified, open it
    if (param.openMode != OPEN_MODE::NONE) {
        // Begin operations
        if (auto ccode = endpoint->beginEndpoint(param.openMode)) return ccode;

        // If we are a sync style driver, open the key value store
        if (endpoint->capabilities & Url::PROTOCOL_CAPS::SYNC) {
            // Key-Value storage
            if (auto ccode = endpoint->openKeyValueStorage()) return ccode;
        }
    }

    // And return the new endpoint
    return endpoint;
}

//-------------------------------------------------------------------------
/// @details
///		Static function to easily create an endpoint
///	@param[in]	param
///		The parameters for the endpoint
//-------------------------------------------------------------------------
ErrorOr<ServiceEndpoint> IServiceEndpoint::getSourceEndpoint(
    ENDPOINT_PARAM &&param) noexcept {
    return getEndpoint(ENDPOINT_MODE::SOURCE, param);
}

//-------------------------------------------------------------------------
/// @details
///		Static function to easily create an endpoint
///	@param[in]	param
///		The parameters for the endpoint
//-------------------------------------------------------------------------
ErrorOr<ServiceEndpoint> IServiceEndpoint::getTargetEndpoint(
    ENDPOINT_PARAM &&param) noexcept {
    return getEndpoint(ENDPOINT_MODE::TARGET, param);
}

//-------------------------------------------------------------------------
/// @details
///		Inserts a filter into the pipe. This is only valid during
///     beginGlobal
///	@param[in]	filter
///		Name of filter to instantiate
/// @param[in]  config
///     Configuration of the filter
///	@returns
///		Error
//-------------------------------------------------------------------------
Error IServiceEndpoint::insertFilter(const Text &filterName,
                                     const json::Value &filterConfig) {
    // Check to make sure this is a valid op
    if (pipeStackIndex < 0)
        throw APERR(Ec::InvalidCommand, "Only available during beginGlobal");

    // Create the filter object
    IPipeType filter;
    filter.id = filterName;
    filter.logicalType = filterName;
    filter.physicalType = filterName;
    filter.connConfig = filterConfig;

    // Ensure pipeStack is valid and insert the filter at the specified index
    if (pipeStackIndex < 0 || static_cast<size_t>(pipeStackIndex) > pipeStack.size())
        throw APERR(Ec::OutOfRange, "Invalid pipe stack index");

    // Insert the filter at the current index
    pipeStack.insert(pipeStack.begin() + pipeStackIndex + 1, std::move(filter));

    // Increment the index after the insertion
    pipeStackIndex++;
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Open the endpoints key value store
///	@returns
///		Error
//-------------------------------------------------------------------------
Error IServiceEndpoint::openKeyValueStorage() noexcept {
    // get keystore parameter
    Text keyStoreUrlText;
    if (auto ccode =
            config.taskConfig.lookupAssign("keystore", keyStoreUrlText))
        return ccode;
    if (keyStoreUrlText.empty()) return {};

    // open keystore
    Url keyStoreUrl{keyStoreUrlText};
    Text subKey;
    if (auto ccode = getConfigSubKey(subKey)) return ccode;
    if (!subKey)
        return APERR(Ec::InvalidCommand,
                     "Configuration subkey is required to open key store");
    // Key format would consists from
    //  - the physical type of the endpoint
    //  - the logical type of the endpoint
    //  - the config subkey for the endpoint
    // For example, `python_ms-sharepoint_` where
    //  - `python` is the physical type of the endpoint
    //  - `ms-sharepoint` is the logical type of the endpoint
    //  - `` (empty string) is the config subkey for the endpoint (empty in case
    //  of SharePoint online)
    Text serviceKey =
        _ts(config.physicalType, "_", config.logicalType, "_", subKey);
    LOGT("Opening keystore with key", serviceKey);
    if (auto ccode = keystore::open(keyStoreUrl, serviceKey); ccode.hasCcode())
        return ccode.ccode();
    else
        m_keyStore = std::move(*ccode);

    return {};
}

}  // namespace rocketride::store