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

//-----------------------------------------------------------------------------
// A STOP IS NO ERROR.
//
// A stop (SIGTERM, Ctrl+C, Ctrl+Break) sets the global cancel, and every
// thread that waits then ends with Ec::Cancelled. Each of them used to be
// written as an error: a stopped pipeline task wrote one >ERR line per queue
// thread (64 by default), then more for the scan and the flush.
// Only a cancel during a stop is no longer written, whatever raised it: it
// cannot be told apart from the stop's own. The monitor still keeps it, since
// a task can report the errors it kept as its result. A cancel with no stop
// and any other error during a stop are written as before
//-----------------------------------------------------------------------------
namespace {
// Everything the monitor writes while fn runs
template <typename Fn>
Text stopWritten(Fn &&fn) {
    auto path = testPath() / "monitor-stop.txt";
    FILE *capture = std::fopen(path.gen().c_str(), "w+");
    REQUIRE(capture);

    auto &options = log::options();
    auto saved = options.logFile;
    options.logFile = capture;
    {
        util::Guard restore{[&] {
            options.logFile = saved;
            std::fclose(capture);
        }};
        fn();
    }

    auto text = file::fetchString(path);
    REQUIRE_NO_ERROR(text);
    return *text;
}

bool stopWrote(const Text &text, TextView message) {
    return text.find(message) != Text::npos;
}

template <typename MonitorType>
void checkStopCancel(TextView type) {
    // App turns colors and decoration off for the whole process
    auto colors = log::options().disableAllColors;
    auto decoration = log::options().forceDecoration;
    util::Guard logScope{[&] {
        log::options().disableAllColors = colors;
        log::options().forceDecoration = decoration;
    }};

    MonitorType mon{engine::monitor::Monitor::FactoryArgs{type}};

    // Each error is made before the capture: APERR itself logs an error
    // when the error trace level is on (--trace=error)
    SECTION("without a stop a cancel is written") {
        auto failures =
            APERR(Ec::Cancelled, "Too many consecutive failures:", 5);
        auto flush = APERR(Ec::Cancelled, "Unable to flush the queue");
        auto text = stopWritten([&] {
            mon.error(_mv(failures));
            mon.warning(_mv(flush));
        });
        REQUIRE(stopWrote(text, "Too many consecutive failures"));
        REQUIRE(stopWrote(text, "Unable to flush the queue"));
        REQUIRE(mon.errors().size() == 1);
        REQUIRE(mon.warnings().size() == 1);
    }

    SECTION("during a stop") {
        // Set just the flag: globalCancel() also arms a process-exit failsafe
        util::Guard stopScope{[] { ap::async::globalCancelFlag() = true; },
                              [] { ap::async::globalCancelFlag() = false; }};

        SECTION("a cancel is kept but not written") {
            auto wait = APERR(Ec::Cancelled, "Condition wait");
            auto flush = APERR(Ec::Cancelled, "Unable to flush the queue");
            Error returned;
            auto text = stopWritten([&] {
                returned = mon.error(_mv(wait));
                mon.warning(_mv(flush));
            });
            REQUIRE_FALSE(stopWrote(text, "Condition wait"));
            REQUIRE_FALSE(stopWrote(text, "Unable to flush the queue"));

            // A task that reports the errors it kept still sees the stop
            REQUIRE(mon.errors().size() == 1);
            REQUIRE(mon.warnings().size() == 1);

            // The caller still gets its error back
            REQUIRE(returned == Ec::Cancelled);
        }

        SECTION("a cancel wrapped by a caller is the stop too") {
            auto cancel = APERR(Ec::Cancelled, "Thread globally cancelled");
            auto wrapped = APERR(cancel, "Scanning path failed", "/");
            Error returned;
            auto text = stopWritten(
                [&] { returned = mon.error(_mv(wrapped)); });
            REQUIRE_FALSE(stopWrote(text, "Scanning path failed"));
            REQUIRE_FALSE(stopWrote(text, "Thread globally cancelled"));
            REQUIRE(mon.errors().size() == 1);
            REQUIRE(returned == Ec::Cancelled);
        }

        SECTION("any other error is written") {
            auto full = APERR(Ec::Failed, "Disk full");
            auto empty = APERR(Ec::Warning, "Files not found");
            auto text = stopWritten([&] {
                mon.error(_mv(full));
                mon.warning(_mv(empty));
            });
            REQUIRE(stopWrote(text, "Disk full"));
            REQUIRE(stopWrote(text, "Files not found"));
        }
    }
}
}  // namespace

TEST_CASE("monitor::stop: App writes no cancel of a stop") {
    checkStopCancel<engine::monitor::App>("App");
}

TEST_CASE("monitor::stop: Console writes no cancel of a stop") {
    checkStopCancel<engine::monitor::TestConsole>("TestConsole");
}
