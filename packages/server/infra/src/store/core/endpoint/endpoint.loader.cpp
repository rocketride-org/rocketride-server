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

#include <infra_python.h>

namespace rocketride::store {
namespace py = pybind11;

/**
 * @class ILoader
 * @brief Handles loading objects via a pipeline configuration.
 */

//-------------------------------------------------------------------------
/// @details
///		Sets up the endpoint
///	@param[in]	openMode
///		The open mode. Will be either READ or WRITE
///	@returns
///		Error
//-------------------------------------------------------------------------
py::dict ILoader::getPipeStack(const py::dict &pipes = py::dict()) {
    // Convert Python dictionary to JSON format
    auto pipeConfig = python::pyjson::dictToJson(pipes);

    // Define the default task configuration
    json::Value taskConfig = R"({
            "type": "pipeline",
            "nodeId": "d24eca5f-apag-4029-aa90-75fd61fd856e",
            "config": {
                "keystore": "kvsfile://data/keystore.json",
                "service": {
                    "key": "rocketride.null://Null",
                    "name": "Null endpoint",
                    "type": "rocketride.null",
                    "mode": "target",
                    "parameters": {}
                }
            }
        })"_json;

    // Merge the provided pipeline configuration into the service section
    taskConfig["config"]["service"]["pipeline"] = pipeConfig["pipeline"];

    // Assign it a task id - we still have to have it
    taskConfig["taskId"] = _ts(Uuid::create());

    // Obtain a service endpoint for the pipeline execution
    auto endpoint = IServiceEndpoint::getTargetEndpoint({.jobConfig = taskConfig,
                                                         .taskConfig = taskConfig["config"],
                                                         .serviceConfig = taskConfig["config"]["service"],
                                                         .openMode = OPEN_MODE::PIPELINE,
                                                         .stackOnly = true});

    // Ensure the endpoint was successfully created
    if (!endpoint) throw endpoint.ccode();

    // We will examine each filter driver
    bool usesGPU = false;

    // Get the component pipe stacks from the endpoint
    auto complist = py::list();
    for (auto &component : endpoint->pipeStack) {
        // Create our component
        py::dict comp;
        comp["id"] = component.id;
        comp["logicalType"] = component.logicalType;
        comp["physicalType"] = component.physicalType;
        comp["connConfig"] = component.connConfig;
        comp["capabilities"] = component.capabilities;

        // We have a GPU driver, so we need to set the flag
        if (component.capabilities & url::UrlConfig::PROTOCOL_CAPS::GPU) usesGPU = true;

        // Add it
        complist.append(comp);
    }

    // Create a dict from it
    py::dict dict;
    dict["pipeline"] = complist;
    dict["usesGPU"] = usesGPU;

    // Return the result
    return dict;
}

/**
 * @brief Sets up an endpoint to load objects from a defined pipeline.
 * @param pipes A Python dictionary containing the pipeline configuration.
 */
void ILoader::beginLoad(const py::dict &pipes = py::dict()) {
    // Convert Python dictionary to JSON format
    auto pipeConfig = python::pyjson::dictToJson(pipes);

    // Define the default task configuration
    json::Value taskConfig = R"({
            "type": "pipeline",
            "nodeId": "d24eca5f-apag-4029-aa90-75fd61fd856e",
            "config": {
                "keystore": "kvsfile://data/keystore.json",
                "service": {
                    "key": "rocketride.null://Null",
                    "name": "Null endpoint",
                    "type": "rocketride.null",
                    "mode": "target",
                    "parameters": {}
                }
            }
        })"_json;

    // Merge the provided pipeline configuration into the service section
    taskConfig["config"]["service"]["pipeline"] = pipeConfig["pipeline"];

    // Assign it a task id
    taskConfig["taskId"] = _ts(Uuid::create());

    // Obtain a service endpoint for the pipeline execution
    auto endpoint = IServiceEndpoint::getTargetEndpoint({.jobConfig = taskConfig,
                                                         .taskConfig = taskConfig["config"],
                                                         .serviceConfig = taskConfig["config"]["service"],
                                                         .openMode = OPEN_MODE::PIPELINE});

    // Ensure the endpoint was successfully created
    if (!endpoint) throw endpoint.ccode();

    // Store the endpoint instance
    _block() {
        std::lock_guard<std::mutex> lock(m_lock);
        m_target = std::make_shared<LoaderTarget>();
        m_target->endpoint = std::move(*endpoint);
    }
}

/**
 * @brief Cleans up and destroys the pipeline endpoint.
 */
//-----------------------------------------------------------------
/// @details
///		Ends the endpoint this loader created, the way a task's owner
///		ends one: endEndpointRetrying waits for a call still in flight
///		and retries, bounded, so the node's endEndpoint, endInstance
///		and endGlobal all run.
///
///		Releasing the reference alone never ran any of them: nothing
///		told the loader's nodes to release what they held, and the
///		endpoint outlived the load. The reference is dropped either
///		way, as every owner does, so a failed end cannot leave the
///		loader holding an endpoint it has stopped using
//-----------------------------------------------------------------
void ILoader::endLoad() {
    // Taken under the lock, so the endpoint ENDED below is the one this call
    // took: endEndpointRetrying releases the GIL while it waits, and a
    // concurrent beginLoad replacing m_target meanwhile must not leave this
    // call clearing an endpoint it never ended
    LoaderTargetPtr target;
    _block() {
        std::lock_guard<std::mutex> lock(m_lock);
        target = std::move(m_target);
        m_target = {};
    }
    if (!target || !target->endpoint) return;

    auto ccode = target->endpoint->endEndpointRetrying();

    // Ended, so every handle on this state refuses from here. The endpoint
    // itself is kept until the last handle goes, which is what stops a handle
    // taken before the end from reading freed memory after it
    target->ended.store(true);
    if (ccode) throw APERR(ccode, "Failed to end the loader's endpoint");
}

//-----------------------------------------------------------------
/// @details
///		A loader destroyed without endLoad ends its endpoint here, so
///		the node's end runs once whichever way the loader goes. A
///		destructor may not throw, so a failed end is logged and the
///		reference dropped
//-----------------------------------------------------------------
ILoader::~ILoader() {
    LoaderTargetPtr target;
    _block() {
        std::lock_guard<std::mutex> lock(m_lock);
        target = std::move(m_target);
        m_target = {};
    }
    if (!target || !target->endpoint) return;

    if (auto ccode = target->endpoint->endEndpointRetrying()) LOG(Always, "The loader's endpoint did not end:", ccode);
    target->ended.store(true);
}

//-----------------------------------------------------------------
/// @details
///		The shared state a Python handle is built on. A handle holds it,
///		and through it the endpoint's own reference, so a handle may
///		outlive endLoad without outliving the object it names
//-----------------------------------------------------------------
LoaderTargetPtr ILoader::handle() const noexcept {
    std::lock_guard<std::mutex> lock(m_lock);
    return m_target;
}

//-----------------------------------------------------------------
/// @details
///		The endpoint this loader works through, for C++ callers; empty
///		before beginLoad and once the end has run
//-----------------------------------------------------------------
ServiceEndpoint ILoader::endpoint() const noexcept {
    std::lock_guard<std::mutex> lock(m_lock);
    return m_target ? m_target->endpoint : ServiceEndpoint{};
}
}  // namespace rocketride::store
