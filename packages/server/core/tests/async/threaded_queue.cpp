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

namespace rocketride::async {

TEST_CASE("async::ThreadedQueue") {
    ThreadedQueue<int> queue;

    SECTION("Queue dimenstions") {
        REQUIRE(queue.size() == 0);
        queue.push(99);
        REQUIRE(queue.size() == 1);
        auto value = queue.pop();
        REQUIRE(queue.size() == 0);
        REQUIRE(*value == 99);
    };

    SECTION("Queue threads") {
        Error ccode;

        const auto queueProcess = [&queue]() {
            Error ccode;
            while (true) {
                const auto value = queue.pop();
                if (value.hasCcode()) {
                    ccode = value.ccode();
                    break;
                }
                LOG(Test, "Threaded queue process value", value);
            }
            REQUIRE(ccode == Ec::Cancelled);
            return;
        };

        REQUIRE(queue.start(_location, "ThreadedQueue", 4, 32, queueProcess) ==
                Error{});
        for (int x = 0; x < 10; x++) {
            queue.push((int)x);
        }

        REQUIRE(queue.waitForEmpty() == Error{});
        queue.stop();

        // REQUIRE(queue.waitForIdle() == Error{});
        // REQUIRE(queue.flush() == Error{});
    }
}

namespace {

// Starts each thread, but refuses the one at failAt the way the OS does when it
// is out of handles, memory or commit
ThreadedQueue<int>::StarterType refuseAt(uint32_t failAt) {
    return [failAt](Thread &thread, uint32_t index) -> Error {
        if (index == failAt)
            return APERR(Ec::OutOfMemory, "resource unavailable, try again");
        return thread.start();
    };
}

bool says(const Error &ccode, TextView text) {
    return Text{ccode.message()}.find(text) != Text::npos;
}

}  // namespace

TEST_CASE("async::ThreadedQueue under resource pressure") {
    SECTION("a thread refused past the first: the queue runs with the ones that started") {
        ThreadedQueue<int> queue;
        std::atomic<int> processed{0};
        const auto process = [&]() {
            while (!queue.pop().hasCcode()) processed++;
        };

        queue.setStarter(refuseAt(3));
        REQUIRE(queue.start(_location, "pipeline", 6, 32, process) == Error{});

        // The shortfall names how many of how many, and the OS's reason
        REQUIRE(bool(queue.shortfall()));
        REQUIRE(says(queue.shortfall(),
                     "Started 3 of 6 pipeline threads: resource unavailable, try again"));

        // The three that started serve the queue
        for (int x = 0; x < 20; x++) queue.push((int)x);
        REQUIRE(queue.waitForEmpty() == Error{});
        queue.stop();
        REQUIRE(processed == 20);
    }

    SECTION("the first thread refused: the start fails with the OS's reason") {
        ThreadedQueue<int> queue;
        queue.setStarter(refuseAt(0));

        auto ccode = queue.start(_location, "pipeline", 4, 32, [] {});
        REQUIRE(bool(ccode));
        REQUIRE(says(ccode, "Failed to start thread 1 of 4 for pipeline: resource unavailable, try again"));
        REQUIRE(!queue.shortfall());
    }

    SECTION("a restart runs only the new callback, even when a thread is refused") {
        ThreadedQueue<int> queue;
        std::atomic<int> first{0}, second{0};
        const auto processFirst = [&]() {
            while (!queue.pop().hasCcode()) first++;
        };
        const auto processSecond = [&]() {
            while (!queue.pop().hasCcode()) second++;
        };

        REQUIRE(queue.start(_location, "pipeline", 2, 32, processFirst) == Error{});
        queue.stop();

        // The two stopped threads are gone: the count is of the new ones,
        // and no item reaches the first callback
        queue.setStarter(refuseAt(2));
        REQUIRE(queue.start(_location, "pipeline", 4, 32, processSecond) == Error{});
        REQUIRE(says(queue.shortfall(),
                     "Started 2 of 4 pipeline threads: resource unavailable, try again"));

        for (int x = 0; x < 20; x++) queue.push((int)x);
        REQUIRE(queue.waitForEmpty() == Error{});
        queue.stop();
        REQUIRE(second == 20);
        REQUIRE(first == 0);
    }

    SECTION("every thread started: no shortfall") {
        ThreadedQueue<int> queue;
        const auto process = [&]() {
            while (!queue.pop().hasCcode()) {
            }
        };
        REQUIRE(queue.start(_location, "pipeline", 4, 32, process) == Error{});
        REQUIRE(!queue.shortfall());
        queue.stop();
    }
}

}  // namespace rocketride::async
