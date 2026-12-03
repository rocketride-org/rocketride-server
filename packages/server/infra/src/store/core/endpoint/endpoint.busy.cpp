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

#if !ROCKETRIDE_PLAT_WIN
#include <time.h>
#endif

namespace rocketride::store::busy {

namespace {
//-------------------------------------------------------------------------
/// @details
///		The counter: the pipes out across every endpoint, the busy CPU
///		booked so far, and the clock when the count left zero. g_marked
///		says whether that read succeeded: a read that failed is not a
///		time, so the interval it starts is never measured from it.
///		g_clock is a test's clock, or nullptr for the process's.
//-------------------------------------------------------------------------
std::mutex g_lock;
int g_open = 0;
uint64_t g_busyNs = 0;
uint64_t g_markNs = 0;
bool g_marked = false;
Clock g_clock = nullptr;

//-------------------------------------------------------------------------
/// @details
///		Read the process's CPU clock: every thread's kernel and user time.
///	@param[out] ns
///		The CPU in nanoseconds; left alone when the read fails
///	@returns
///		false when the clock could not be read
//-------------------------------------------------------------------------
bool readProcessCpuNs(uint64_t &ns) noexcept {
#if ROCKETRIDE_PLAT_WIN
    // Kernel and user time of every thread, in 100 ns units
    FILETIME created, exited, kernel, user;
    if (!::GetProcessTimes(::GetCurrentProcess(), &created, &exited, &kernel,
                           &user))
        return false;
    auto ticks = [](const FILETIME &time) {
        return (static_cast<uint64_t>(time.dwHighDateTime) << 32) |
               time.dwLowDateTime;
    };
    ns = (ticks(kernel) + ticks(user)) * 100;
    return true;
#else
    // User and system time of every thread
    timespec now{};
    if (::clock_gettime(CLOCK_PROCESS_CPUTIME_ID, &now) != 0) return false;
    ns = static_cast<uint64_t>(now.tv_sec) * 1'000'000'000ull +
         static_cast<uint64_t>(now.tv_nsec);
    return true;
#endif
}

//-------------------------------------------------------------------------
/// @details
///		Read the counter's clock. Call under g_lock.
//-------------------------------------------------------------------------
bool readClock(uint64_t &ns) noexcept {
    return g_clock ? g_clock(ns) : readProcessCpuNs(ns);
}

//-------------------------------------------------------------------------
/// @details
///		The CPU since the count left zero. Call under g_lock. Nothing when
///		the mark or this read failed, or the clock went back: an interval
///		that cannot be measured adds nothing, rather than a wrapped
///		subtraction or CPU from before the first pipe went out.
//-------------------------------------------------------------------------
uint64_t sinceMark() noexcept {
    uint64_t now = 0;
    if (!g_marked || !readClock(now) || now < g_markNs) return 0;
    return now - g_markNs;
}
}  // namespace

uint64_t processCpuNs() noexcept {
    uint64_t ns = 0;
    return readProcessCpuNs(ns) ? ns : 0;
}

void setClock(Clock clock) noexcept {
    std::lock_guard guard{g_lock};
    g_clock = clock;
}

void pipeBusy() noexcept {
    std::lock_guard guard{g_lock};
    if (g_open++ == 0) g_marked = readClock(g_markNs);
}

void pipeIdle() noexcept {
    std::lock_guard guard{g_lock};
    if (g_open <= 0) return;
    if (--g_open == 0) g_busyNs += sinceMark();
}

uint64_t busyCpuNs() noexcept {
    std::lock_guard guard{g_lock};
    return g_busyNs + (g_open > 0 ? sinceMark() : 0);
}

}  // namespace rocketride::store::busy
