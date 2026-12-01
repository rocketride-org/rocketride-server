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

#if !ROCKETRIDE_PLAT_WIN
#include <time.h>
#endif

namespace engine::store::busy {

namespace {
//-------------------------------------------------------------------------
/// @details
///		The counter: the pipes out across every endpoint, the busy CPU
///		booked so far, and the process clock when the count left zero.
//-------------------------------------------------------------------------
std::mutex g_lock;
int g_open = 0;
uint64_t g_busyNs = 0;
uint64_t g_markNs = 0;
}  // namespace

uint64_t processCpuNs() noexcept {
#if ROCKETRIDE_PLAT_WIN
    // Kernel and user time of every thread, in 100 ns units
    FILETIME created, exited, kernel, user;
    if (!::GetProcessTimes(::GetCurrentProcess(), &created, &exited, &kernel,
                           &user))
        return 0;
    auto ticks = [](const FILETIME &time) {
        return (static_cast<uint64_t>(time.dwHighDateTime) << 32) |
               time.dwLowDateTime;
    };
    return (ticks(kernel) + ticks(user)) * 100;
#else
    // User and system time of every thread
    timespec now{};
    if (::clock_gettime(CLOCK_PROCESS_CPUTIME_ID, &now) != 0) return 0;
    return static_cast<uint64_t>(now.tv_sec) * 1'000'000'000ull +
           static_cast<uint64_t>(now.tv_nsec);
#endif
}

void pipeBusy() noexcept {
    std::lock_guard guard{g_lock};
    if (g_open++ == 0) g_markNs = processCpuNs();
}

void pipeIdle() noexcept {
    std::lock_guard guard{g_lock};
    if (g_open <= 0) return;
    if (--g_open == 0) g_busyNs += processCpuNs() - g_markNs;
}

uint64_t busyCpuNs() noexcept {
    std::lock_guard guard{g_lock};
    return g_busyNs + (g_open > 0 ? processCpuNs() - g_markNs : 0);
}

}  // namespace engine::store::busy
