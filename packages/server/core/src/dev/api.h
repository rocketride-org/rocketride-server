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

#include <atomic>

// Forward declare Error in the ap space
namespace rocketride {
class Error;
}  // namespace rocketride

namespace rocketride::dev {

template <typename... DebugInfo>
void enterDebugger(Location location, DebugInfo&&... info) noexcept;

template <typename... DebugInfo>
[[noreturn]] void fatality(Location location, DebugInfo&&... info) noexcept;

using FatalityHandler =
    std::function<void(Location location, const Error& ccode)>;

[[nodiscard]] size_t registerFatalityHandler(
    FatalityHandler&& handler) noexcept;
void deRegisterFatalityHandler(size_t slot) noexcept;
// Whether a handler was ever registered: the monitor's, or on Linux with
// --dumps Crashpad's, which plat::init registers before the monitor's
ROCKETRIDE_CORE_API bool fatalityHandlerEverRegistered() noexcept;

ROCKETRIDE_CORE_API void onFatality(Location location, const Error& ccode) noexcept;
ROCKETRIDE_CORE_API bool& bugCheck() noexcept;
ROCKETRIDE_CORE_API bool& fatalityExecuting() noexcept;
ROCKETRIDE_CORE_API std::atomic<bool>& fatalityFinished() noexcept;

using CrashOutputDrainCallback = void (*)() noexcept;
ROCKETRIDE_CORE_API void setCrashOutputDrainCallback(
    CrashOutputDrainCallback callback) noexcept;
ROCKETRIDE_CORE_API void drainOutputForCrash() noexcept;

}  // namespace rocketride::dev
