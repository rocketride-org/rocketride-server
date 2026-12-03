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
///		Constructor - creates underlying python objects and binds them
///		to the handles.
//-------------------------------------------------------------------------
IPythonEndpointBase::IPythonEndpointBase(const FactoryArgs &args) noexcept
    : Parent(args) {
    // Get our service definition
    auto service = IServices::getServiceDefinition(args.filter.logicalType);
    if (!service) {
        m_boundError = service.ccode();
        return;
    }
    const auto &serviceDef = **service;

    // Determine the package to import from serviceDef.nodePath, if specified,
    // or from pipeType.logicalType - otherwise
    auto servicePath = serviceDef.nodePath
                           ? static_cast<TextView>(serviceDef.nodePath)
                           : static_cast<TextView>(pipeType.logicalType);

    // Load the <path>.IEndpoint submodule - file-per-class is the contract
    rocketride::python::LockPython lock;
    const Text moduleName = _ts(servicePath, ".IEndpoint");
    auto pyModule = rocketride::python::loadModule(moduleName, true);
    if (!pyModule) {
        m_boundError = pyModule.ccode();
        return;
    }

    // Save the module
    m_pyModule = *pyModule;

    // Define this so we can set a breakpoint if we need to
    auto python = localfcn()->Error {
        // This is not optional
        if (!py::hasattr(m_pyModule, "IEndpoint"))
            return APERR(Ec::InvalidModule, "Class IEndpoint is missing");

        // Create the python endpoint instance
        m_pyEndpoint = m_pyModule.attr("IEndpoint")();

        // Initialize the python endpoint with this host service
        m_pyEndpoint.attr("endpoint") =
            py::cast(static_cast<IServiceEndpoint *>(this));

        // WHICH NODE this is, the engine's own record of it. A self-driven
        // source may ask for its credential in beginEndpoint, and the
        // request has to name the node asking; without this the endpoint
        // has no node to name and the call is refused before it is sent
        m_pyEndpoint.attr("_rr_node") = std::string(pipeType.id);
        return {};
    };

    // Instantiate the IEndpoint class in python
    m_boundError = callPython(python);
}

//-------------------------------------------------------------------------
/// @details
///		Destructor - ends the endpoint. We need to do this here since, if
///		we just let the IServiceEndpoint do it, it will only clean up
///		itself, not our allocations. We will also make sure our python
///		ptrs are clean up properly
//-------------------------------------------------------------------------
IPythonEndpointBase::~IPythonEndpointBase() noexcept {
    // Make sure the endpoint is cleaned up
    endEndpoint();

    // Clean up python side
    _block() {
        python::LockPython lock;

        m_pyEndpoint = {};
        m_pyModule = {};
    }
}

//-------------------------------------------------------------------------
/// @details
///		Applies endpoint configuration and updates _rr_node on the Python
///		IEndpoint with the pipeline component id (from credential.node or
///		pipeline.source), since the constructor runs before setConfig and
///		only sees the provider name in pipeType.id.
//-------------------------------------------------------------------------
Error IPythonEndpointBase::setConfig(
    const json::Value &jobConfig, const json::Value &taskConfig,
    const json::Value &serviceConfig) noexcept {
    if (auto ccode = Parent::setConfig(jobConfig, taskConfig, serviceConfig))
        return ccode;

    if (m_boundError) return {};

    auto lookupString = [](const json::Value &obj, const char *section,
                           const char *key) noexcept -> Text {
        if (!obj.isObject() || !obj.isMember(section) ||
            !obj[section].isObject())
            return {};
        const auto &sub = obj[section];
        if (!sub.isMember(key) || !sub[key].isString()) return {};
        return sub[key].asString();
    };

    Text node = lookupString(config.serviceConfig, "credential", "node");
    if (node.empty() && config.serviceMode == SERVICE_MODE::SOURCE) {
        node = lookupString(config.serviceConfig, "pipeline", "source");
        if (node.empty())
            node = lookupString(config.taskConfig, "pipeline", "source");
    }
    if (node.empty()) return {};

    const auto python = localfcn()->Error {
        if (m_pyEndpoint) m_pyEndpoint.attr("_rr_node") = std::string(node);
        return {};
    };
    return callPython(python);
}

//-------------------------------------------------------------------------
/// @details
///		Begins the endpoint operation
//-------------------------------------------------------------------------
Error IPythonEndpointBase::beginEndpoint(OPEN_MODE openMode_) noexcept {
    if (m_boundError) return m_boundError;

    // Do not call beginEndpoint/endEndpoint of the python node for commitScan
    auto taskType = config.jobConfig["type"].asString();

    // @@HACK - Another barnacle - this should be handled by the python
    // endpoint driver itself.
    if (taskType != task::commit_scan::Task::Type) {
        // Hack:
        //  Config.openMode is needed in Python's IEndpont::beginEndpoint, but
        //  is not passed there. It is set in Parent::beginEndpoint. Reset is
        //  required because Parent::beginEndpoint checks it.
        util::Guard pipes{[&] { config.openMode = openMode_; },
                          [&] { config.openMode = OPEN_MODE::NONE; }};

        // Define this so we can set a breakpoint if we need to
        auto python = localfcn()->Error {
            // A lifecycle callback is node code the engine calls directly,
            // with no chain mark: marked so the caller restriction in
            // getPipe fires inside it as it does on a lane
            if (py::hasattr(m_pyEndpoint, "beginEndpoint")) {
                LifecycleScope lifecycle;
                m_pyEndpoint.attr("beginEndpoint")();
            }
            return {};
        };

        // Start the endpoint
        if (auto ccode = callPython(python)) return ccode;
    }

    // Call the parent first so open mode is set
    if (auto ccode = Parent::beginEndpoint(openMode_)) return ccode;

    // And done
    return {};
};

//-------------------------------------------------------------------------
/// @details
///		Sets up the endpoint
///	@param[in]	openMode
///		The open mode. Will be either READ or WRITE
///	@returns
///		Error
//-------------------------------------------------------------------------
Error IPythonEndpointBase::signal(const Text &signal,
                                  json::Value &param) noexcept {
    // End the python endpoint
    const auto python = localfcn()->Error {
        // If it doesn't have the signal function, done
        if (!py::hasattr(m_pyEndpoint, "signal")) return {};

        // Call the signal function
        m_pyEndpoint.attr("signal")(signal, param);
        return {};
    };

    // Call it
    if (auto ccode = callPython(python)) return ccode;

    // And call the parent
    return Parent::signal(signal, param);
}

//-------------------------------------------------------------------------
/// @details
///		End the endpoint operation
/// @param[in] path
///		The path to wrap
/// @param[out] url
//		Receives the url encoded path
//-------------------------------------------------------------------------
Error IPythonEndpointBase::endEndpoint() noexcept {
    // The first error is the one returned, but neither a node that never
    // bound nor a node whose endEndpoint() failed skips the parent's end
    // (third round, item 4): every stack and global is still ended, each
    // endInstance and endGlobal runs, and the pipes still out are given back
    // (the busy-CPU window closes). Before, either returned at once and the
    // whole teardown was skipped for the life of the process
    Error first = m_boundError;

    // The calls into the pipes from other threads, and the getPipe() and
    // putPipe() calls in progress, end first: a call still in
    // flight runs the node's code, which reaches the node's IEndpoint, so it
    // ran against an ended one when the node's endEndpoint() came first. One
    // that does not end in time leaves the endpoint whole, the node's
    // endEndpoint() not run and its module kept, as the parent's end leaves
    // the stacks (see IServiceEndpoint::endEndpoint); the parent's end runs
    // this again, at once, before its teardown
    if (!endPipeCalls())
        return APERR(Ec::Timeout,
                     "The endpoint was not ended: a call into its pipes from "
                     "another thread did not finish in 5 seconds; it is left "
                     "whole for it",
                     config.logicalType);

    // End the python endpoint
    const auto python = localfcn()->Error {
        Error ccode;

        // If we setup the endpoint
        if (m_pyEndpoint) {
            // Do not call beginEndpoint/endEndpoint of the python node for
            // commitScan
            auto taskType = config.jobConfig["type"].asString();

            // @@HACK Use taskType == task::commit_scan::Task::Type - do not use
            // Txticmp - that is the old C way. Also, this should always be
            // called regardless of the task type
            if (Txticmp(taskType, task::commit_scan::Task::Type) != 0) {
                // This may actually fail, so grab the return code
                ccode = _callChk([&] {
                    if (py::hasattr(m_pyEndpoint, "endEndpoint")) {
                        LifecycleScope lifecycle;
                        m_pyEndpoint.attr("endEndpoint")();
                    }
                    return Error{};
                });
            }

            // Release the endpoint
            m_pyEndpoint = {};
        }

        // Release the module if we have it
        m_pyModule = {};
        return ccode;
    };

    // Call it, unless the node never bound (there is no Python endpoint)
    if (!m_boundError)
        if (auto ccode = callPython(python)) first = ccode;

    // And call the parent, whatever came before
    auto parent = Parent::endEndpoint();
    return first ? first : parent;
};

}  // namespace rocketride::store::python_base
