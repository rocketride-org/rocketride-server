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

namespace engine::store::filter::pipe {
//-------------------------------------------------------------------------
/// @details
///     In the PIPELINE mode, loads the Python module 'ai.web.metrics' and
///     stores it in `m_metrics`. Importing it hands the engine its metrics
///     entry points once (engLib._bindMetrics); the node engine has
///     imported it already, at its start (ai.node). The task does not start
///     without them: a Python half that does not bind them does not match
///     this engine. Then calls the bound `_taskMetricsBegin`.
/// @retval Error
///     Returns an error if the module cannot be loaded, the entry points
///     are not bound, or the hook fails; success otherwise.
//-------------------------------------------------------------------------
Error IFilterGlobal::beginFilterGlobal() noexcept {
    endpoint->config.jobConfig.lookupAssign("taskId", m_taskId);

    if (m_openMode == OPEN_MODE::PIPELINE) {
        LOGT("Task metrics load");
        auto python = localfcn {
            // Import and store the Python metrics module: the import binds
            // the entry points, if the node engine has not already
            m_metrics = py::module::import("ai.web.metrics");
        };
        if (auto ccode = callPython(python)) return ccode;

        // No entry points: the Python half does not match this engine
        if (!metricsEntry)
            return APERR(Ec::NotFound,
                         "The engine's metrics are not bound: ai.web.metrics "
                         "does not match this engine (engLib._bindMetrics)");

        LOGT("Task metrics begin");
        if (auto ccode = callMetrics(&MetricsEntry::taskBegin)) return ccode;
    }

    return {};
}

IFilterGlobal::~IFilterGlobal() noexcept {
    if (m_metrics) {
        if (::Py_IsInitialized()) {
            engine::python::LockPython lock;
            m_metrics = {};
        } else {
            m_metrics.release();
        }
    }
}

//-------------------------------------------------------------------------
/// @details
///     In the PIPELINE mode, calls the bound `_taskMetricsEnd`. Used to
///     indicate the ending of a pipeline task operation.
/// @retval Error
///     Returns an error if the Python interaction fails, or success otherwise.
//-------------------------------------------------------------------------
Error IFilterGlobal::endFilterGlobal() noexcept {
    Error ccode;
    if (m_openMode == OPEN_MODE::PIPELINE) {
        LOGT("Task metrics end");
        ccode = callMetrics(&MetricsEntry::taskEnd);
    }

    if (m_metrics) {
        if (::Py_IsInitialized()) {
            engine::python::LockPython lock;
            m_metrics = {};
        } else {
            m_metrics.release();
        }
    }

    return ccode;
}

//-------------------------------------------------------------------------
/// @details
///     Calls the bound `_taskMetricsObjectBegin`. Used to indicate the
///     start of a pipeline operation.
/// @retval Error
///     Returns an error if the Python interaction fails, or success otherwise.
//-------------------------------------------------------------------------
Error IFilterGlobal::beginObjectMetrics(size_t pipeId, Entry &entry) noexcept {
    LOGT("Task metrics object begin");
    return callMetrics(&MetricsEntry::objectBegin, pipeId, &entry);
}

//-------------------------------------------------------------------------
/// @details
///     Calls the bound `_taskMetricsObjectEnd`. Used to indicate the end of
///     a pipeline operation.
/// @param[in] entry
///     The entry object that contains the metrics data.
/// @retval Error
///     Returns an error if the Python interaction fails, or success otherwise.
//-------------------------------------------------------------------------
Error IFilterGlobal::endObjectMetrics(size_t pipeId, Entry &entry) noexcept {
    LOGT("Task metrics object end");
    return callMetrics(&MetricsEntry::objectEnd, pipeId, &entry);
}

//-------------------------------------------------------------------------
/// @details
///     Calls one of the bound task hooks with the task ID and an optional
///     entry object, in PIPELINE mode. The hook is the one the engine holds
///     (metricsEntry), never looked up by name.
/// @param[in] hook
///     The hook: a member of MetricsEntry.
/// @param[in] pipeId
///     An optional ID of the pipe to use for the hook function.
/// @param[in] entry
///     An optional entry object to pass to the hook function.
/// @retval Error
///     Returns an error if the operation is not in PIPELINE mode, if the task
///     ID is not set, if the entry points are not bound, or if the hook fails
//-------------------------------------------------------------------------
Error IFilterGlobal::callMetrics(py::object MetricsEntry::*hook,
                                 size_t pipeId, Entry *entry) noexcept {
    if (m_openMode != OPEN_MODE::PIPELINE)
        return APERR(Ec::InvalidCommand,
                     "Metrics can only be used in PIPELINE mode");

    if (!m_taskId)
        return APERR(Ec::InvalidParam, "Task ID is required for metrics");

    if (!metricsEntry)
        return APERR(Ec::NotFound, "The engine's metrics are not bound");

    auto python = localfcn {
        // The hook the engine holds
        const py::object &fn = metricsEntry->*hook;

        // Call the hook with the task ID and pipeId, entry if specified
        if (entry)
            fn(m_taskId, pipeId, *entry);
        else
            fn(m_taskId);
    };

    return callPython(python);
}
}  // namespace engine::store::filter::pipe
