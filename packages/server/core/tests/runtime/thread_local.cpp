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

#include "test.h"

namespace rocketride {

// On Linux the C++ runtime asks glibc's __cxa_thread_atexit_impl to run these
// destructors; a do-nothing definition of that name in the engine would take
// over glibc's for the whole process, and none would run
static std::atomic<int> g_threadLocalsDestroyed;

struct ThreadLocalDestroyCounter {
    ~ThreadLocalDestroyCounter() noexcept { g_threadLocalsDestroyed++; }
};

static void useThreadLocal() noexcept {
    [[maybe_unused]] static thread_local ThreadLocalDestroyCounter counter;
}

TEST_CASE("runtime::thread_local") {
    g_threadLocalsDestroyed = 0;

    SECTION("A std::thread's object is destroyed when the thread ends") {
        std::thread thread(useThreadLocal);
        thread.join();
        REQUIRE(g_threadLocalsDestroyed == 1);
    }

    SECTION("An async::Thread's object is destroyed when the thread ends") {
        async::Thread thread{_location, "threadLocal"};
        REQUIRE(!thread.start([]() noexcept { useThreadLocal(); }));
        REQUIRE(!thread.join());
        REQUIRE(g_threadLocalsDestroyed == 1);
    }
}

}  // namespace rocketride
