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

#include "../store.h"

namespace rocketride::store {

//-----------------------------------------------------------------------------
// A scan that finds nothing warns that its paths may be wrong. A scan that a
// stop cut short found nothing because it stopped, so it does not warn
//-----------------------------------------------------------------------------
namespace {
// Raises the stop once the scan's work is done and before it counts what it
// found, as a stop that arrives during the scan would
class ScanStopScanner final : public rocketride::store::scan::Scanner {
public:
    bool stopAtEnd = false;

protected:
    Error addScanObject(rocketride::store::scan::ScanContext &, Entry &,
                        const file::Path &) noexcept override {
        return {};
    }

    Error flushTask() noexcept override {
        if (stopAtEnd) rocketride::async::globalCancelFlag() = true;
        return {};
    }
};

// The base Monitor keeps the warnings (the first 25)
class ScanStopMonitor final : public rocketride::monitor::Monitor {
public:
    using Monitor::Monitor;

    void updateMonitor() noexcept override {}
};

// Whether a scan of a source with nothing in it warned that it found no file
bool scanWarnedNotFound(bool stop) {
    auto task = R"(
        {
            "config": {
                "service": {
                    "filters": ["rocketride.null"],
                    "key": "rocketride.null://Null",
                    "name": "Null endpoint",
                    "type": "rocketride.null",
                    "mode": "source",
                    "parameters": {}
                }
            },
            "taskId": "7c1e9a52-3b8d-4f60-a2e7-5d9c0b4f8e13",
            "nodeId": "e2b74d1a-9c05-4e83-b6f1-3a8d2c7e5b90"
        }
    )"_json;
    auto config = task["config"];
    auto service = config["service"];

    // Made before this test's monitor takes the suite's place, so it pauses
    // the suite's; the scanner raises the stop
    test::TestStop stopScope{false};

    auto capture = makePtr<ScanStopMonitor>(
        _location, rocketride::monitor::Monitor::FactoryArgs{"scanStopTest"});
    REQUIRE(capture);
    auto *recorder = (*capture).get();

    auto previous = std::move(rocketride::config::monitor());
    rocketride::config::monitor() =
        castMovePtr<rocketride::monitor::Monitor>(std::move(*capture));
    util::Guard monitorScope{
        [&] { rocketride::config::monitor() = std::move(previous); }};

    auto endpoint = IServiceEndpoint::getSourceEndpoint(
        {.jobConfig = task,
         .taskConfig = config,
         .serviceConfig = service,
         .openMode = OPEN_MODE::SOURCE});
    REQUIRE_NO_ERROR(endpoint);

    {
        ScanStopScanner scanner;
        scanner.stopAtEnd = stop;
        (void)scanner.scan(*endpoint);
    }

    // The stop ends with the scan
    rocketride::async::globalCancelFlag() = false;
    REQUIRE_NO_ERROR((*endpoint)->endEndpoint());

    for (auto &warning : recorder->warnings())
        if (Text{warning.message()}.find("Files not found") != Text::npos)
            return true;
    return false;
}
}  // namespace

TEST_CASE("store::scan: a stop is no empty scan") {
    SECTION("a scan that found nothing warns") {
        REQUIRE(scanWarnedNotFound(false));
    }

    SECTION("a scan the stop cut short does not warn") {
        REQUIRE_FALSE(scanWarnedNotFound(true));
    }
}

}  // namespace rocketride::store
