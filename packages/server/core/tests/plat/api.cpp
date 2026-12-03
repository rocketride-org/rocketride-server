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

namespace rocketride::plat {

TEST_CASE("plat::env") {
    static constexpr auto key = "APLIB_TEST_VAR"_tv;
    // Use a new value each time to ensure we're not seeing some previous test's
    // settings
    const auto value = _ts(Uuid::create());
    plat::setEnv(key, value);
    REQUIRE(plat::env(key) == value);

    SECTION("Default value") {
        // Test querying randomly named environment variable with a default
        // value
        REQUIRE(plat::envOr(_ts(Uuid::create()), value) == value);
    }
}

//-----------------------------------------------------------------------------
// A VALUE IS READ AT WHATEVER LENGTH IT IS.
//
// The Windows read used a fixed `char buffer[1024]` and took the value only
// when it fit. GetEnvironmentVariableA answers with the size it NEEDS when it
// does not, so the guard was false and the function returned nothing: a value
// of 1,024 characters or more read as UNSET. PATH is 1,451 characters on an
// ordinary Windows developer machine, so `$ENV[PATH]` in a pipeline was left
// unexpanded and reported as a variable with no value set.
//
// The lengths below straddle that old boundary on purpose: 1,023 passed
// before, 1,024 did not, and several thousand is the ordinary case for a
// search path. The non-ASCII section is the other half of the same change -
// the narrow call returned its value in the ANSI code page, which this
// engine's Text is not.
//-----------------------------------------------------------------------------
TEST_CASE("plat::envValue reads a value of any length") {
    const Text key = _ts("APLIB_ENV_LEN_", Uuid::create());

    SECTION("the lengths around the old 1024-byte buffer") {
        for (const size_t length : {size_t(1), size_t(1023), size_t(1024),
                                    size_t(1025), size_t(8192)}) {
            INFO("length " << length);
            const Text written(length, 'x');
            plat::setEnv(key, written);

            Text read;
            REQUIRE(plat::envValue(key, read) == plat::EnvRead::Set);
            REQUIRE(read.size() == length);
            REQUIRE(read == written);

            // And the plain reader, which every other caller uses, agrees
            REQUIRE(plat::env(key) == written);
        }
    }

    SECTION("a non-ASCII value survives the round trip") {
        // Through the wide calls on Windows: the narrow pair stored and
        // returned this in the ANSI code page, so it came back mangled
        // even at a length that fit
        const Text written = "caf\xc3\xa9 \xe6\x97\xa5\xe6\x9c\xac";
        plat::setEnv(key, written);

        Text read;
        REQUIRE(plat::envValue(key, read) == plat::EnvRead::Set);
        REQUIRE(read == written);
    }

    SECTION("a variable set to NOTHING is Set with an empty value") {
        // THE TWO PLATFORMS HAVE TO AGREE ABOUT THIS, and they did not.
        // A variable set to "" exists, so the read says Set; what a
        // CALLER does with an empty value is the caller's rule.
        //
        // On Windows the sizing call answers 1 for such a variable - the
        // terminator alone - and the read then writes 0 characters and
        // answers 0. Reading that 0 as a failure made it NotSet here
        // while POSIX called it Set, so the same environment gave two
        // answers depending on the machine. The last error code is what
        // tells an empty value from a missing one
        plat::setEnv(key, "");

        Text read = "untouched";
        REQUIRE(plat::envValue(key, read) == plat::EnvRead::Set);
        REQUIRE(read.empty());

        // And the plain reader cannot tell it from unset, which is why
        // the one caller that must tell them apart asks envValue
        REQUIRE_FALSE(plat::env(key));
    }

    SECTION("a name nothing has set is NotSet, and leaves the value alone") {
        Text read = "untouched";
        REQUIRE(plat::envValue(_ts("APLIB_ENV_NONE_", Uuid::create()), read)
                == plat::EnvRead::NotSet);
        REQUIRE(read == "untouched");
        REQUIRE_FALSE(plat::env(_ts("APLIB_ENV_NONE_", Uuid::create())));
    }
}

TEST_CASE("plat::accountFromUsername") {
    REQUIRE(plat::accountFromUsername("domain\\user") == "user"_tv);
    REQUIRE(plat::accountFromUsername("user@domain.local") ==
            "user@domain.local"_tv);
}

TEST_CASE("plat::domainFromUsername") {
    REQUIRE(plat::domainFromUsername("domain\\user") == "domain"_tv);
    REQUIRE_FALSE(plat::domainFromUsername("user@domain.local"));
}

}  // namespace rocketride::plat
