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

namespace rocketride::store {
namespace py = pybind11;

//-----------------------------------------------------------------------------
/// @details
///		What a loader and every handle it has handed out share.
///
///		The endpoint is held BY REFERENCE here, so a Python handle that
///		outlives endLoad keeps the endpoint alive instead of pointing at
///		freed memory, and `ended` makes such a handle refuse rather than act.
///		Before this change it was not needed: the filter and global
///		reference cycles kept the endpoint alive - the very leak this
///		ending it properly is what made the lifetime real
//-----------------------------------------------------------------------------
struct LoaderTarget {
    ServiceEndpoint endpoint;
    std::atomic<bool> ended{false};
};
using LoaderTargetPtr = std::shared_ptr<LoaderTarget>;

/// The handle `loader.target` hands Python: a plain struct holding the shared
/// state, because pybind special-cases std::shared_ptr and will not bind one
/// as a value type
struct LoaderHandle {
    LoaderTargetPtr state;

    // The endpoint this handle stands for when it is NOT the loader's own:
    // an endpoint reached through the handle (`loader.target.target`) is
    // handed back as a handle too, and this is the endpoint it forwards to.
    // Held by reference, so it stays alive for as long as the handle does.
    // Empty on the handle `loader.target` itself, which forwards to the
    // loader's endpoint
    ServiceEndpoint nested;
};

//
// This class defines the main endpoint for loading. This
// essentially creates a target endpont to write to.
//
class ILoader {
public:
    // Default constructor, really doesn't do anything
    ILoader() {}

    // Ends the endpoint when endLoad did not, so a node's endEndpoint,
    // endInstance and endGlobal run once however the loader goes.
    // Out of line, so the endpoint's full type is visible, and it never
    // throws
    ~ILoader();

    // A loader OWNS its endpoint and ends it when it goes, so a copy's
    // destructor would end an endpoint the original still works through.
    // There is no sane copy of a loader, so there is none
    ILoader(const ILoader &) = delete;
    ILoader &operator=(const ILoader &) = delete;

    // Begin load establishes the endpoint
    void beginLoad(const py::dict &pipes);

    // Destroy the endpoint
    void endLoad();

    // Static function to get the pipe stack from the pipe specifications
    static py::dict getPipeStack(const py::dict &pipes);

    // The shared state a handle is built on, or an empty pointer before
    // beginLoad. Taken under the lock
    LoaderTargetPtr handle() const noexcept;

    // The endpoint this loader works through, for C++ callers that used to
    // read `target` directly; empty once it has been ended
    ServiceEndpoint endpoint() const noexcept;

private:
    // beginLoad, endLoad and the destructor are serialised: endLoad releases
    // the GIL while it waits for calls in flight, and a concurrent beginLoad
    // used to be able to replace the endpoint meanwhile, leaving endLoad to
    // clear a NEW endpoint it had never ended
    mutable std::mutex m_lock;
    LoaderTargetPtr m_target;
};
}  // namespace rocketride::store
