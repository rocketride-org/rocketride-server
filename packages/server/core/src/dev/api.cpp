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

#include <core.h>

namespace {

using namespace rocketride;

file::Path &actualCrashDumpLocation() noexcept {
    static file::Path dir = std::filesystem::temp_directory_path();
    return dir;
}

}  // namespace

namespace rocketride::dev {

// Crash dumps hold process memory, so the engine writes them only when asked
app::Opt Dumps{"--dumps"};

bool dumpsEnabled() noexcept {
    // Read like the --log.* switches, except that a value which is not a
    // boolean leaves dumps off rather than ending the engine
    if (!Dumps)
        return false;
    auto enabled = _fsc<bool>(*Dumps);
    return enabled.hasValue() && enabled.value();
}

size_t g_nextSlot = 1;
std::map<size_t, FatalityHandler> g_fatalityHandlers;
std::atomic<bool> g_fatalityFinished{false};
std::atomic<CrashOutputDrainCallback> g_crashOutputDrain{nullptr};
static_assert(std::atomic<CrashOutputDrainCallback>::is_always_lock_free,
              "g_crashOutputDrain must be lock-free");

bool &bugCheck() noexcept {
    static bool check = plat::IsDebug ? true : false;
    return check;
}

bool &fatalityExecuting() noexcept {
    static bool flag = false;
    return flag;
}

std::atomic<bool> &fatalityFinished() noexcept { return g_fatalityFinished; }

void setCrashOutputDrainCallback(CrashOutputDrainCallback callback) noexcept {
    g_crashOutputDrain.store(callback, std::memory_order_release);
}

void drainOutputForCrash() noexcept {
    if (auto cb = g_crashOutputDrain.load(std::memory_order_acquire)) cb();
}

size_t registerFatalityHandler(FatalityHandler &&handler) noexcept {
    auto slot = g_nextSlot++;
    g_fatalityHandlers[slot] = std::move(handler);
    return slot;
}

void deRegisterFatalityHandler(size_t slot) noexcept {
    g_fatalityHandlers.erase(slot);
}

bool fatalityHandlerEverRegistered() noexcept {
    return g_nextSlot > 1;
}

void onFatality(Location location, const Error &ccode) noexcept {
    auto handlers = g_fatalityHandlers;
    for (auto &[slot, handler] : handlers) _call(handler, location, ccode);
}

Text &crashDumpPrefix() noexcept {
    static Text prefix;
    return prefix;
}

const file::Path &crashDumpLocation() noexcept {
    return actualCrashDumpLocation();
}

void crashDumpLocation(const file::Path &path) noexcept {
    actualCrashDumpLocation() = path;
}

Text createCrashDumpName(TextView extension) noexcept {
    StackTextVector components;

    // Name dumps with the EXE name
    components.emplace_back(app::execPath().fileName(true));

    // Include the version and build hash (if known), which helps with
    // identifying the corresponding symbols
    if (auto version = app::projectVersion())
        components.emplace_back(std::move(version));

    if (auto buildHash = app::buildHash())
        components.emplace_back(std::move(buildHash));

    // Hostname
    components.emplace_back(plat::hostName());

    // Current timestamp (UTC) in abbreviated ISO 8601 format (eliding dashes
    // and colons)
    components.emplace_back(
        time::formatDateTime(time::nowSystem(), "%Y%m%dT%H%M%SZ"));

    // Process ID (for uniqueness)
    components.emplace_back(_ts(async::processId()));

    // User prefix (if set)
    if (auto p = crashDumpPrefix()) components.emplace_back(std::move(p));

    // .mdmp
    components.emplace_back(extension);

    // Build name from dotted components (empty components will not be included)
    // e.g. infra_tests.1.0.0.1895.b03a284.LEGION.20191115T152352Z.{additional
    // prefix}.13128.mdmp
    return string::concat(components, "."_tv);
}

}  // namespace rocketride::dev
