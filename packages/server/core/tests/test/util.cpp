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

//-----------------------------------------------------------------------------
//
// The test macros themselves (test/util.hpp): REQUIRE_NO_ERROR and
// REQUIRE_ERROR each record one Catch assertion when they pass, so a
// case written with them moves the assertion count and prints under -s.
//
// Each check first records a marker (a SUCCEED), then reads the last result
// Catch recorded after the macro: a macro that recorded nothing would leave
// the marker as the last result
//
//-----------------------------------------------------------------------------

#include "test.h"

namespace rocketride::test {

namespace {
//-----------------------------------------------------------------------------
/// @details
///		The message of the last assertion Catch recorded in this case
//-----------------------------------------------------------------------------
std::string lastAssertion() {
    // Catch2's StringRef converts to std::string only explicitly
    return std::string(Catch::getResultCapture().getLastResult()->getMessage());
}
}  // namespace

TEST_CASE(
    "test: REQUIRE_NO_ERROR and REQUIRE_ERROR record an assertion when "
    "they pass") {
    SECTION("REQUIRE_NO_ERROR on an Error") {
        SUCCEED("marker");
        REQUIRE_NO_ERROR(Error{});
        const auto recorded = lastAssertion();
        REQUIRE(recorded == "REQUIRE_NO_ERROR( Error{} )");
    }

    SECTION("REQUIRE_NO_ERROR on an ErrorOr holding a value") {
        ErrorOr<int> held{1};
        SUCCEED("marker");
        REQUIRE_NO_ERROR(held);
        const auto recorded = lastAssertion();
        REQUIRE(recorded == "REQUIRE_NO_ERROR( held )");
    }

    SECTION("REQUIRE_ERROR on the expected code and message") {
        const auto missing = APERR(Ec::NotFound, "The thing is gone");
        SUCCEED("marker");
        REQUIRE_ERROR(missing, Ec::NotFound, "is gone");
        const auto recorded = lastAssertion();
        REQUIRE(recorded.starts_with("REQUIRE_ERROR( missing, Ec::NotFound"));
    }

    SECTION("REQUIRE_ERROR on the expected code, no message given") {
        ErrorOr<int> failed = APERR(Ec::InvalidParam, "Not a number");
        SUCCEED("marker");
        REQUIRE_ERROR(failed, Ec::InvalidParam);
        const auto recorded = lastAssertion();
        REQUIRE(
            recorded.starts_with("REQUIRE_ERROR( failed, Ec::InvalidParam"));
    }
}

}  // namespace rocketride::test
