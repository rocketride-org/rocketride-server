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

namespace rocketride::test {

// Use these so you can do:
// REQUIRE_THROWS_WITH(..., Contains|EndsWith|...)
using Catch::Matchers::ContainsSubstring;
using Catch::Matchers::EndsWith;
using Catch::Matchers::StartsWith;

// Simple macro to break test case SECTIONs into subunits
#define SUBSECTION(description) LOG(Test, description);

// Wrappers for wrap Catch's macros with calls to _ts on the arguments
#define FAIL_MSG(...) FAIL(_ts(__VA_ARGS__))
#define SUCCEED_MSG(...) SUCCEED(_ts(__VA_ARGS__))

//-----------------------------------------------------------------------------
// A couple very useful macros to check to make sure that a result, if it
// is an Errror type, that it did not get an error, or the an ErrorOr type
// also did not get an error but actually received a value.
//
// Each records one Catch assertion when it passes (a SUCCEED naming the
// check), as REQUIRE does: without it a case written with these moves no
// assertion count and prints nothing under -s, so a count cannot show that
// the case ran
//-----------------------------------------------------------------------------

inline const Error &__toError(const Error &err) { return err; }
template <class T>
inline const Error &__toError(const ErrorOr<T> &val) {
    return val.check();
}

// The variable is named __noError, not ccode, because `ccode` is what this
// codebase calls an Error everywhere: REQUIRE_NO_ERROR(ccode) expanded to
// `auto ccode = __toError(ccode)`, which uses the name before it is
// initialised - a compile error in the caller's file naming a variable the
// caller cannot see. REQUIRE_ERROR below already prefixes its own two for
// the same reason
#define REQUIRE_NO_ERROR(cond)                                      \
    do {                                                            \
        if (auto __noError = ::rocketride::test::__toError(cond)) { \
            INFO("REQUIRE_NO_ERROR( " #cond " )");                  \
            FAIL_MSG(__noError);                                    \
        } else {                                                    \
            SUCCEED("REQUIRE_NO_ERROR( " #cond " )");               \
        }                                                           \
    } while (false)

#define REQUIRE_ERROR(COND, CODE, ...)                                                                   \
    do {                                                                                                 \
        auto __actualError = ::rocketride::test::__toError(COND);                                        \
        auto __expectedError = APERR(CODE, __VA_ARGS__);                                                 \
        if (__actualError.code() != __expectedError.code() ||                                            \
            __expectedError.message() && !__actualError.message().contains(__expectedError.message())) { \
            INFO("REQUIRE_ERROR( " #COND ", " #CODE ", " #__VA_ARGS__ " )");                             \
            FAIL_MSG(__actualError);                                                                     \
        } else {                                                                                         \
            SUCCEED("REQUIRE_ERROR( " #COND ", " #CODE ", " #__VA_ARGS__ " )");                          \
        }                                                                                                \
    } while (false)

// Prefixed for the same reason as the two above: `err` and `ccode` are both
// names a caller naturally has in hand, and either passed as `cond` would
// expand to a self-initialising declaration. Nobody has written
// REQUIRE_VALUE(err) yet, which is luck rather than safety
#define REQUIRE_VALUE(cond, val)                          \
    do {                                                  \
        auto __result = (cond);                           \
        if (auto __valueCode = __result.check()) {        \
            INFO("REQUIRE_VALUE( " #cond ", " #val " )"); \
            FAIL_MSG(__valueCode);                        \
        } else {                                          \
            INFO("REQUIRE_VALUE( " #cond ", " #val " )"); \
            REQUIRE(__result.value() == val);             \
        }                                                 \
    } while (false)

// Enable relevant logging for each unit test by default
inline static app::Opt Diag{"--diag", "0"};

// Configure Catch to break into the debugger when a unit test fails (on by
// default for debug builds)
inline static app::Opt Break{"--break", plat::IsDebug ? "1" : "0"};

inline bool isDiagnosticLoggingEnabled() noexcept { return _fs<bool>(*Diag); }

// Current Catch2 test name
inline Text currentTestName(bool normalizeForFilePath = false) noexcept {
    return Catch::getResultCapture().getCurrentTestName();
}

// Was the current Catch2 test requested explicitly at the command line?
inline bool isCurrentTestSpecifiedExplicitly() noexcept {
    const auto testName = currentTestName();
    for (size_t i = 1; i < app::cmdline().size(); ++i) {
        auto param = app::cmdline().at(i);
        // Is it a flag?
        if (param.startsWith('-')) {
            // Is it one of ours?  If so, no test name was specified; bail
            if (param.startsWith("--")) return false;
            // Otherwise, it's probably a Catch flag (e.g. -a); keep looking
        } else
            return param.equalsNoCase(testName);
    }
    return false;
}

inline auto datasetsPath() noexcept {
    auto path = app::execDir() / "datasets";
    ASSERTD_MSG(file::exists(path), "Datasets folder missing", path);
    return path;
}

inline auto newTestPath() { return app::execDir() / "test_files" / _ts(Format::HEX, crypto::randomNumber<uint16_t>()); }

inline file::Path &TestPath() noexcept {
    static file::Path path = newTestPath();
    return path;
}

// Gets the test files temp dir for the unit test
inline const auto &testPath() noexcept(false) {
    auto &path = TestPath();
    ASSERTD_MSG(!file::mkdir(path), "Failed to create path", path);
    return path;
}

inline auto testPath(const file::Path &requiredFile, const file::Path &targetDir) noexcept {
    auto source = datasetsPath() / requiredFile;
    auto target = targetDir / requiredFile;
    try {
        if (file::exists(target)) *file::remove(target);

        *file::copy(source, target);
        LOG(Test, "Copied", source, "=>", target);
    } catch (const Error &ccode) {
        dev::fatality(_location, "Failed to copy", source, "=>", target, ccode);
    }
    return target;
}

inline auto testPath(const file::Path &requiredFile) noexcept {
    // By default, copy to test_files
    return testPath(requiredFile, testPath());
}

// Enable relevant logging for each unit if --diag=1 has been specified
using LogScope = std::optional<util::Scope>;
template <typename... Levels>
LogScope enableTestLogging(Levels &&...levels) noexcept {
    if (!isDiagnosticLoggingEnabled()) return {};

    return log::enableLevelScope(levels...);
}

}  // namespace rocketride::test
