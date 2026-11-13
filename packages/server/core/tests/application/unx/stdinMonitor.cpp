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

#include <fcntl.h>
#include <sys/resource.h>
#include <unistd.h>
#include <atomic>
#include <chrono>
#include <future>
#include <thread>

using namespace ap;

// Puts a descriptor in the place of stdin. At the end it stops the monitor,
// which polls stdin until then, and puts the old stdin back.
struct MonitoredStdin {
    explicit MonitoredStdin(int fd) : m_old(::dup(STDIN_FILENO)) {
        // With stdin closed at the start, the new descriptor may be 0 already
        if (fd != STDIN_FILENO) {
            ::dup2(fd, STDIN_FILENO);
            ::close(fd);
        }
    }

    ~MonitoredStdin() {
        application::stopStdinMonitor();
        if (m_old < 0) {
            ::close(STDIN_FILENO);
        } else {
            ::dup2(m_old, STDIN_FILENO);
            ::close(m_old);
        }
    }

    int m_old;
};

// A monitor that never waits uses as much CPU time as the clock shows in this
// window. A busy machine gives it less, which can hide the defect but not fail
// a good monitor.
static constexpr std::chrono::milliseconds stdinWindow{500};

static std::chrono::microseconds processCpuTime() {
    rusage usage{};
    ::getrusage(RUSAGE_SELF, &usage);
    return std::chrono::seconds(usage.ru_utime.tv_sec + usage.ru_stime.tv_sec) +
           std::chrono::microseconds(usage.ru_utime.tv_usec +
                                     usage.ru_stime.tv_usec);
}

TEST_CASE("application::stdinMonitor") {
    SECTION("A stdin that is always ready does not keep a core busy") {
        const int null = ::open("/dev/null", O_RDONLY);
        REQUIRE(null >= 0);
        std::atomic<bool> closed{false};
        MonitoredStdin monitored{null};
        application::setStdinCloseCallback([&closed] { closed = true; });
        application::startStdinMonitor();

        const auto before = processCpuTime();
        std::this_thread::sleep_for(stdinWindow);
        REQUIRE(processCpuTime() - before < stdinWindow / 2);

#if ROCKETRIDE_PLAT_LIN
        // With --autoterm the engine would end at its start. macOS does not
        // poll devices and may report one as closed
        REQUIRE_FALSE(closed);
#endif
    }

    SECTION("The close of a pipe with unread input is seen") {
        int ends[2];
        REQUIRE(::pipe(ends) == 0);
        REQUIRE(::write(ends[1], "x", 1) == 1);

        std::promise<void> closed;
        MonitoredStdin monitored{ends[0]};
        application::setStdinCloseCallback([&closed] { closed.set_value(); });
        application::startStdinMonitor();

        // Open, with unread input: always ready, and not closed
        auto seen = closed.get_future();
        const auto before = processCpuTime();
        REQUIRE(seen.wait_for(stdinWindow) == std::future_status::timeout);
        REQUIRE(processCpuTime() - before < stdinWindow / 2);

        ::close(ends[1]);
        // The limit only keeps a failure from hanging the suite
        REQUIRE(seen.wait_for(std::chrono::seconds(60)) ==
                std::future_status::ready);
    }
}
