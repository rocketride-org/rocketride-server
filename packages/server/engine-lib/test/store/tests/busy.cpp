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

namespace {
//-------------------------------------------------------------------------
/// @details
///		Burn this process's CPU until its clock has advanced by ``ns``.
//-------------------------------------------------------------------------
void burn(uint64_t ns) {
    auto start = engine::store::busy::processCpuNs();
    while (engine::store::busy::processCpuNs() - start < ns) {
    }
}

constexpr uint64_t CONST_BURN_NS = 60'000'000ull;  // 60 ms, beyond the Windows clock tick
}  // namespace

TEST_CASE("store::busy") {
    auto task = R"(
        {
            "config": {
                "service": {
                    "filters": ["pipe", "null", "bottom"],
                    "key": "null://Null",
                    "name": "Null endpoint",
                    "type": "null",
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
        auto idle = engine::store::busy::busyCpuNs();
        burn(CONST_BURN_NS);
        REQUIRE(engine::store::busy::busyCpuNs() == idle);

        auto pipe = endpoint->getPipe();
        REQUIRE_NO_ERROR(pipe);
        burn(CONST_BURN_NS);
        auto during = engine::store::busy::busyCpuNs();
        REQUIRE(during >= idle + CONST_BURN_NS / 2);

        REQUIRE_NO_ERROR(endpoint->putPipe(*pipe));
        auto after = engine::store::busy::busyCpuNs();
        REQUIRE(after >= during);
        burn(CONST_BURN_NS);
        REQUIRE(engine::store::busy::busyCpuNs() == after);
    }

    SECTION("pipes out at the same time count their overlap once") {
        auto idle = engine::store::busy::busyCpuNs();
        auto first = endpoint->getPipe();
        REQUIRE_NO_ERROR(first);
        auto second = endpoint->getPipe();
        REQUIRE_NO_ERROR(second);
        burn(CONST_BURN_NS);
        REQUIRE_NO_ERROR(endpoint->putPipe(*first));
        burn(CONST_BURN_NS);
        REQUIRE_NO_ERROR(endpoint->putPipe(*second));
        auto both = engine::store::busy::busyCpuNs() - idle;

        // Busy throughout both burns, once: not once per pipe
        REQUIRE(both >= CONST_BURN_NS);
        REQUIRE(both < 4 * CONST_BURN_NS);

        auto after = engine::store::busy::busyCpuNs();
        burn(CONST_BURN_NS);
        REQUIRE(engine::store::busy::busyCpuNs() == after);
    }

    REQUIRE_NO_ERROR(endpoint->endEndpoint());
}
