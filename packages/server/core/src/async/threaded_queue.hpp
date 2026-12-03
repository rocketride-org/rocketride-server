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

namespace rocketride::async {

// Threaded queues provides a thread and a queue for an arbitrary number of
// threads, each queue is handed to each thread when they are started and
// the threads consume the queues input, while also stealing queue items
// from other threads if their queue runs dry
template <typename T>
class ThreadedQueue : public Queue<T> {
    using Parent = Queue<T>;

public:
    static constexpr auto LogLevel = Lvl::Buffer;

    using CallbackType = std::function<void()>;

    // Starts one of the queue's threads, given it and its index; tests
    // replace it (setStarter) to make a chosen thread's start fail
    using StarterType = std::function<Error(async::Thread &, uint32_t)>;

    ThreadedQueue(size_t maxDepth = std::numeric_limits<size_t>::max()) : Parent(maxDepth) {};
    ~ThreadedQueue() noexcept {
        // Same as stop
        stop();
    }

    // Starts the thread count requested, all serving the one queue. A thread
    // fails to start when the OS refuses it (out of handles, memory or
    // commit): with at least one started, the queue runs with those, and
    // shortfall() says how many and why; with none started it fails, the
    // OS's reason in the error
    Error start(Location location, TextView namePrefix, uint32_t threadCount,
                size_t queueDepth, CallbackType &&callback) noexcept {
        // Stop if we are already started, and drop the stopped threads: each
        // keeps the callback it was built with, and Thread::start would run
        // it again beside the new ones
        stop();
        m_threads.clear();

        // Set the new depth
        Parent::setDepth(queueDepth);

        // If we bail early stop
        auto stopGuard = util::Guard{[&]() noexcept { stop(); }};
        m_shortfall = {};

        // Create the threads
        for (unsigned i = 0; i < threadCount; i++) {
            m_threads.emplace_back(location, _ts(namePrefix, "-", i), callback);
        }

        // Now start them, until the OS refuses one
        uint32_t started = 0;
        for (auto &thread : m_threads) {
            auto ccode = m_starter ? m_starter(thread, started) : thread.start();
            if (!ccode) {
                started++;
                continue;
            }

            // None started: the queue cannot run
            if (!started) {
                auto failed =
                    APERRT(ccode, _ts("Failed to start thread 1 of ", threadCount,
                                      " for ", namePrefix, ": ", ccode.message()));
                m_threads.clear();
                return failed;
            }

            // Some did: the queue runs with those, and says why the rest did not
            m_shortfall =
                APERR(Ec::Warning, _ts("Started ", started, " of ", threadCount,
                                       " ", namePrefix,
                                       " threads: ", ccode.message()));
            break;
        }

        // Keep the threads that run (the ones after the refusal never started);
        // idle is when they all wait
        while (m_threads.size() > started) m_threads.pop_back();
        m_threadCount = started;

        // Abort the fail safe
        stopGuard.cancel();
        return {};
    }

    // Why start() runs fewer threads than asked, as a warning naming how many
    // started of how many and the OS's reason; empty when all started
    const Error &shortfall() const noexcept { return m_shortfall; }

    // For tests: start each thread through starter instead of Thread::start
    void setStarter(StarterType &&starter) noexcept {
        m_starter = std::move(starter);
    }

    // Force stops all the threads and deinits the queues
    void stop() noexcept {
        // Cancel the queue
        Parent::cancel();

        // Stop each thread
        for (auto &thread : m_threads) thread.stop();

        // Clear the queue
        Parent::reset();
    }

    // Waits for all the queues to empty, operates in two modes:
    //
    // complete - Marks queue complete, joins on threads (complete
    // will wake up the threads)
    //
    // not complete - Just waits for queue count to drop to zero
    // then returns (threads will continue waiting)
    //
    Error flush(bool complete = true) noexcept {
        // All done, now we need to flush the queue
        Error ccode;

        // First mark all the queues complete if requested, this is important as
        // we need all our queues to operate as one
        if (complete) Parent::complete();

        // Drain the queues next
        ccode = Parent::flush(false);

        if (complete) {
            // If this is the end, join on the threads
            for (auto &thread : m_threads) {
                if (auto joinCode = thread.join())
                    ccode = APERRT(joinCode, "Failed to join on thread",
                                   thread.name()) ||
                            ccode;
            }

            // Clear the thread list
            m_threads.clear();

            // Reset the queue
            Parent::reset();
        } else {
            // Not the end, wait until our pop count == the thread count, this
            // indicates the threads are doing no work (but we'll still wake up
            // if someone sets the global cancel flag ala sleepCheck)
            while (Parent::popWaitCount() != m_threads.size()) {
                if (auto ccode = async::sleepCheck(_location, .5s))
                    return ccode;
            }
        }

        return ccode;
    }

    // Waits for all the threads to be waiting and the queue to be
    // empty
    Error waitForIdle() { return Parent::waitForIdle(m_threadCount); }

private:
    // Group of threads and their associated queues
    std::vector<async::Thread> m_threads;
    uint32_t m_threadCount = 0;

    // Why the last start() runs fewer threads than asked; empty when all started
    Error m_shortfall;

    // Starts each thread when set (tests); Thread::start otherwise
    StarterType m_starter;
};

}  // namespace rocketride::async
