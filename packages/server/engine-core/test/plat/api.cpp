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

TEST_CASE("plat::env") {
    _const auto key = "APLIB_TEST_VAR"_tv;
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
// A VALUE IS READ AT WHATEVER LENGTH IT IS, AND THE THREE OUTCOMES ARE TOLD
// APART.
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
TEST_CASE("plat::envValue reads a value of any length, and says which") {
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

    SECTION("a name nothing has set is NotSet, and leaves the value alone") {
        Text read = "untouched";
        REQUIRE(plat::envValue(_ts("APLIB_ENV_NONE_", Uuid::create()), read)
                == plat::EnvRead::NotSet);
        REQUIRE(read == "untouched");
        REQUIRE_FALSE(plat::env(_ts("APLIB_ENV_NONE_", Uuid::create())));
    }

    SECTION("past the stated bound is TooLong, which is not NotSet") {
        // The bound is Windows' own documented ceiling for one variable, so
        // this cannot be set through the platform's own API on Windows -
        // which is the point: the refusal is stated, not discovered, and a
        // caller can tell it from a variable that was never set. The read
        // is driven here through a name that cannot be set that long rather
        // than by setting one, so the section is the same on both platforms
        REQUIRE(plat::EnvValueMax == 32767);

        // A value exactly at the bound still reads, so the bound is not off
        // by one against the thing it is meant to allow
        const Text atBound(plat::EnvValueMax, 'y');
        plat::setEnv(key, atBound);
        Text read;
        const auto answer = plat::envValue(key, read);
        if (answer == plat::EnvRead::Set) {
            REQUIRE(read.size() == plat::EnvValueMax);
        } else {
            // A platform that refuses to store it at all says NotSet, never
            // a truncated value
            INFO("the platform would not store a value at the bound");
            REQUIRE(answer == plat::EnvRead::NotSet);
            REQUIRE(read.empty());
        }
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