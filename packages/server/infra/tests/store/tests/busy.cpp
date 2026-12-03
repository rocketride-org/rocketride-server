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

namespace {
//-------------------------------------------------------------------------
/// @details
///		Burn this process's CPU until its clock has advanced by ``ns``.
//-------------------------------------------------------------------------
void burn(uint64_t ns) {
    auto start = rocketride::store::busy::processCpuNs();
    while (rocketride::store::busy::processCpuNs() - start < ns) {
    }
}

constexpr uint64_t CONST_BURN_NS = 60'000'000ull;  // 60 ms, beyond the Windows clock tick

//-------------------------------------------------------------------------
/// @details
///		The test's clock: g_testNs, or a failed read while g_testFails.
//-------------------------------------------------------------------------
uint64_t g_testNs = 0;
bool g_testFails = false;

bool testClock(uint64_t &ns) noexcept {
    if (g_testFails) return false;
    ns = g_testNs;
    return true;
}

//-------------------------------------------------------------------------
/// @details
///		The counter reads the test's clock while this lives, and the
///		process's again however the section ends.
//-------------------------------------------------------------------------
struct TestClock {
    TestClock() noexcept { rocketride::store::busy::setClock(testClock); }
    ~TestClock() { rocketride::store::busy::setClock(nullptr); }
};
}  // namespace

TEST_CASE("store::busy") {
    auto task = R"(
        {
            "config": {
                "service": {
                    "filters": ["pipe", "rocketride.null", "bottom"],
                    "key": "rocketride.null://Null",
                    "name": "Null endpoint",
                    "type": "rocketride.null",
                    "mode": "source",
                    "parameters": {}
                }
            },
            "taskId": "2f6c1a8e-7b3d-4e9a-a5c1-9d0e8f7a6b52",
            "nodeId": "5d4c3b2a-1f0e-4d9c-8b7a-6f5e4d3c2b10"
        }
    )"_json;

    auto config = task["config"];
    auto service = config["service"];
    auto endpoint = IServiceEndpoint::getTargetEndpoint(
        {.jobConfig = task, .taskConfig = config, .serviceConfig = service});
    REQUIRE_NO_ERROR(endpoint);
    REQUIRE_NO_ERROR(endpoint->beginEndpoint(OPEN_MODE::SCAN));

    SECTION("the busy CPU grows only while a pipe is out") {
        auto idle = rocketride::store::busy::busyCpuNs();
        burn(CONST_BURN_NS);
        REQUIRE(rocketride::store::busy::busyCpuNs() == idle);

        auto pipe = endpoint->getPipe();
        REQUIRE_NO_ERROR(pipe);
        burn(CONST_BURN_NS);
        auto during = rocketride::store::busy::busyCpuNs();
        REQUIRE(during >= idle + CONST_BURN_NS / 2);

        REQUIRE_NO_ERROR(endpoint->putPipe(*pipe));
        auto after = rocketride::store::busy::busyCpuNs();
        REQUIRE(after >= during);
        burn(CONST_BURN_NS);
        REQUIRE(rocketride::store::busy::busyCpuNs() == after);
    }

    SECTION("pipes out at the same time count their overlap once") {
        auto idle = rocketride::store::busy::busyCpuNs();
        auto start = rocketride::store::busy::processCpuNs();
        auto first = endpoint->getPipe();
        REQUIRE_NO_ERROR(first);
        auto second = endpoint->getPipe();
        REQUIRE_NO_ERROR(second);
        burn(CONST_BURN_NS);
        REQUIRE_NO_ERROR(endpoint->putPipe(*first));
        burn(CONST_BURN_NS);
        REQUIRE_NO_ERROR(endpoint->putPipe(*second));
        auto both = rocketride::store::busy::busyCpuNs() - idle;
        auto elapsed = rocketride::store::busy::processCpuNs() - start;

        // Busy throughout both burns, once: never more than the process
        // used across the whole span, as once per pipe would be (three
        // burns' worth against the two the process used)
        REQUIRE(both >= CONST_BURN_NS);
        REQUIRE(both <= elapsed);

        auto after = rocketride::store::busy::busyCpuNs();
        burn(CONST_BURN_NS);
        REQUIRE(rocketride::store::busy::busyCpuNs() == after);
    }

    SECTION("a period whose clock read failed adds nothing") {
        auto idle = rocketride::store::busy::busyCpuNs();
        TestClock clock;

        // The read at the end fails: the open period reads as nothing and
        // closes as nothing, instead of wrapping below its mark
        g_testFails = false;
        g_testNs = 1'000'000'000ull;
        auto failedEnd = endpoint->getPipe();
        REQUIRE_NO_ERROR(failedEnd);
        g_testFails = true;
        REQUIRE(rocketride::store::busy::busyCpuNs() == idle);
        REQUIRE_NO_ERROR(endpoint->putPipe(*failedEnd));
        REQUIRE(rocketride::store::busy::busyCpuNs() == idle);

        // The read at the start fails: a later good read charges nothing
        // from before the pipe went out
        auto failedStart = endpoint->getPipe();
        REQUIRE_NO_ERROR(failedStart);
        g_testFails = false;
        g_testNs = 5'000'000'000ull;
        REQUIRE(rocketride::store::busy::busyCpuNs() == idle);
        REQUIRE_NO_ERROR(endpoint->putPipe(*failedStart));
        REQUIRE(rocketride::store::busy::busyCpuNs() == idle);

        // Both reads good: the period counts, and the total kept through
        // the failures is where it adds
        g_testNs = 6'000'000'000ull;
        auto measured = endpoint->getPipe();
        REQUIRE_NO_ERROR(measured);
        g_testNs += 2'000'000ull;
        REQUIRE(rocketride::store::busy::busyCpuNs() == idle + 2'000'000ull);
        REQUIRE_NO_ERROR(endpoint->putPipe(*measured));
        REQUIRE(rocketride::store::busy::busyCpuNs() == idle + 2'000'000ull);
    }

    REQUIRE_NO_ERROR(endpoint->endEndpoint());
}

}  // namespace rocketride::store
