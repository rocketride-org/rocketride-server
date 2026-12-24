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

namespace {
// What the job of the next run returns from exec()
Error g_statusJobError;

class ExecuteStatusTask final : public task::ITask {
public:
    using ITask::ITask;

    _const auto Factory =
        Factory::makeFactory<ExecuteStatusTask, task::ITask>(
            "executeStatusTest");

protected:
    Error beginTask() noexcept override { return {}; }
    Error exec() noexcept override { return g_statusJobError; }
    Error endTask() noexcept override { return {}; }
};

// Keeps every status line; the base Monitor keeps the errors (the first 25)
class ExecuteStatusMonitor final : public monitor::Monitor {
public:
    using Monitor::Monitor;

    std::vector<Text> statuses;

    void status(TextView status) noexcept override {
        statuses.emplace_back(status);
    }
    void updateMonitor() noexcept override {}
};

struct ExecuteStatusRun {
    Error result;
    std::vector<Text> statuses;
    size_t errors = 0;
};

ExecuteStatusRun runStatusTask(Text type) {
    REQUIRE_NO_ERROR(Factory::registerFactory(ExecuteStatusTask::Factory));
    util::Guard factoryScope{
        [] { Factory::deregisterFactory(ExecuteStatusTask::Factory); }};

    auto capture = makePtr<ExecuteStatusMonitor>(
        _location, monitor::Monitor::FactoryArgs{"executeStatusTest"});
    REQUIRE(capture);
    auto *recorder = (*capture).get();

    auto previous = _mv(config::monitor());
    config::monitor() = castMovePtr<monitor::Monitor>(_mv(*capture));
    util::Guard monitorScope{[&] { config::monitor() = _mv(previous); }};

    json::Value cmd;
    cmd["type"] = type;

    ExecuteStatusRun run;
    run.result = task::executeTask({}, cmd);
    run.statuses = recorder->statuses;
    run.errors = recorder->errors().size();
    return run;
}
}  // namespace

TEST_CASE("task::executeTask reports a failed job as Failed") {
    SECTION("a job error") {
        g_statusJobError = APERR(Ec::Failed, "Disk full");
        auto run = runStatusTask("executeStatusTest");
        REQUIRE(run.statuses == std::vector<Text>{"Failed: Disk full"});
        REQUIRE(run.errors == 1);
    }
    SECTION("a cancel error without a stop request") {
        g_statusJobError =
            APERR(Ec::Cancelled, "Too many consecutive failures:", 5);
        auto run = runStatusTask("executeStatusTest");
        REQUIRE(run.statuses ==
                std::vector<Text>{"Failed: Too many consecutive failures: 5"});
        REQUIRE(run.errors == 1);
    }
    SECTION("a job that cannot be created") {
        auto run = runStatusTask("executeStatusTestMissing");
        REQUIRE(run.result);
        REQUIRE(run.statuses.size() == 1);
        REQUIRE(run.statuses.front().starts_with("Failed: "));
        REQUIRE(run.errors == 1);
    }
}

TEST_CASE("task::executeTask does not report a stopped job as Failed") {
    // Set just the flag: globalCancel() also arms a process-exit failsafe
    util::Guard stopScope{[] { ap::async::globalCancelFlag() = true; },
                          [] { ap::async::globalCancelFlag() = false; }};

    SECTION("the job ends with the stop") {
        g_statusJobError = APERR(Ec::Cancelled);
        auto run = runStatusTask("executeStatusTest");
        REQUIRE(run.result == Ec::Cancelled);
        REQUIRE(run.statuses.empty());

        // The error still goes to the monitor, which keeps it and does not
        // write it (monitor/stop.cpp)
        REQUIRE(run.errors == 1);
    }
    SECTION("a job that cannot be created during the stop still failed") {
        auto run = runStatusTask("executeStatusTestMissing");
        REQUIRE(run.result);
        REQUIRE(run.statuses.size() == 1);
        REQUIRE(run.statuses.front().starts_with("Failed: "));
        REQUIRE(run.errors == 1);
    }
    SECTION("another error during the stop is still a failure") {
        g_statusJobError = APERR(Ec::Failed, "Disk full");
        auto run = runStatusTask("executeStatusTest");
        REQUIRE(run.result == Ec::Failed);
        REQUIRE(run.statuses == std::vector<Text>{"Failed: Disk full"});
        REQUIRE(run.errors == 1);
    }
}
