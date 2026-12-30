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

namespace rocketride::java {

TEST_CASE("java::jni::raiseNativeError") {
    REQUIRE_NO_ERROR(java::init());

    // Get the interface
    GET_JAVA_JNI_THROW(jni);

    // We rarely throw exceptions back into Java, so verify it works
    auto message = "Oopsie daisy!";

    jni.supressExceptionDisplay(true);
    jni.raiseNativeError(message);
    jni.supressExceptionDisplay(false);

    // Retrieve and validate the thrown Java exception
    auto nativeError = jni.getLastError();
    REQUIRE_THROWS(*nativeError);
    REQUIRE(nativeError == Ec::Java);
    REQUIRE(_ts(nativeError).contains(message));

    // getLastError should have cleared the exception state
    REQUIRE_NOTHROW(*jni.getLastError());
}

TEST_CASE("java::detectJvmGcSelection") {
    SECTION("defaults to G1 when neither args nor env select a collector") {
        const auto sel = java::detectJvmGcSelection({}, ""_tv, ""_tv);
        REQUIRE_FALSE(sel.explicitGc);
        REQUIRE_FALSE(sel.explicitNonG1Gc);
    }

    SECTION("detects collector in JAVA_TOOL_OPTIONS and _JAVA_OPTIONS") {
        const auto tool = java::detectJvmGcSelection(
            {}, "-Xmx1g -XX:+UseSerialGC"_tv, ""_tv);
        REQUIRE(tool.explicitGc);
        REQUIRE(tool.explicitNonG1Gc);

        const auto legacy = java::detectJvmGcSelection(
            {}, ""_tv, "\t-XX:+UseParallelGC\n-Dfoo=1"_tv);
        REQUIRE(legacy.explicitGc);
        REQUIRE(legacy.explicitNonG1Gc);

        const auto disabledG1 =
            java::detectJvmGcSelection({}, "-XX:-UseG1GC"_tv, ""_tv);
        REQUIRE(disabledG1.explicitGc);
        REQUIRE(disabledG1.explicitNonG1Gc);
    }

    SECTION("preserves G1 periodic GC when G1 is explicitly selected") {
        const auto sel =
            java::detectJvmGcSelection({}, "-XX:+UseG1GC"_tv, ""_tv);
        REQUIRE(sel.explicitGc);
        REQUIRE_FALSE(sel.explicitNonG1Gc);
    }

    SECTION("respects HotSpot quoting in env options") {
        const auto quotedGc =
            java::detectJvmGcSelection({}, "'-XX:+UseZGC'"_tv, ""_tv);
        REQUIRE(quotedGc.explicitGc);
        REQUIRE(quotedGc.explicitNonG1Gc);

        const auto insideProperty = java::detectJvmGcSelection(
            {}, R"(-Dmsg="hello -XX:+UseSerialGC world" -Xms256m)"_tv, ""_tv);
        REQUIRE_FALSE(insideProperty.explicitGc);
        REQUIRE_FALSE(insideProperty.explicitNonG1Gc);
    }

    SECTION("detects collector in explicit JavaExec args") {
        const auto sel = java::detectJvmGcSelection(
            {"-Xmx2g", "-XX:+UseSerialGC"}, ""_tv, ""_tv);
        REQUIRE(sel.explicitGc);
        REQUIRE(sel.explicitNonG1Gc);
        REQUIRE_FALSE(sel.explicitHeapFreeRatio);
    }

    SECTION("ignores non-collector Use*GC tuning flags") {
        const auto sel = java::detectJvmGcSelection(
            {}, "-XX:+UseMaximumCompactionOnSystemGC -XX:+UseGCOverheadLimit"_tv,
            ""_tv);
        REQUIRE_FALSE(sel.explicitGc);
        REQUIRE_FALSE(sel.explicitNonG1Gc);
    }

    SECTION("tracks effective collector state in HotSpot application order") {
        const auto reenabledG1 = java::detectJvmGcSelection(
            {}, "-XX:-UseG1GC"_tv, "-XX:+UseG1GC"_tv);
        REQUIRE(reenabledG1.explicitGc);
        REQUIRE_FALSE(reenabledG1.explicitNonG1Gc);

        const auto overriddenByUnderscore = java::detectJvmGcSelection(
            {"-XX:+UseG1GC"}, ""_tv, "-XX:+UseSerialGC"_tv);
        REQUIRE(overriddenByUnderscore.explicitGc);
        REQUIRE(overriddenByUnderscore.explicitNonG1Gc);

        const auto overriddenByArgs = java::detectJvmGcSelection(
            {"-XX:+UseG1GC"}, "-XX:-UseG1GC"_tv, ""_tv);
        REQUIRE(overriddenByArgs.explicitGc);
        REQUIRE_FALSE(overriddenByArgs.explicitNonG1Gc);
    }

    SECTION("detects explicit heap free-ratio overrides") {
        const auto minRatio = java::detectJvmGcSelection(
            {"-XX:MinHeapFreeRatio=40"}, ""_tv, ""_tv);
        REQUIRE(minRatio.explicitHeapFreeRatio);

        const auto maxRatio = java::detectJvmGcSelection(
            {}, ""_tv, "-XX:MaxHeapFreeRatio=5"_tv);
        REQUIRE(maxRatio.explicitHeapFreeRatio);
    }

    SECTION("treats -Xminf / -Xmaxf as heap free-ratio overrides") {
        const auto minf =
            java::detectJvmGcSelection({"-Xminf0.4"}, ""_tv, ""_tv);
        REQUIRE(minf.explicitHeapFreeRatio);
        REQUIRE_FALSE(minf.explicitGc);

        const auto maxf = java::detectJvmGcSelection({}, ""_tv, "-Xmaxf0.9"_tv);
        REQUIRE(maxf.explicitHeapFreeRatio);

        const auto toolMinf =
            java::detectJvmGcSelection({}, "-Xminf0.4"_tv, ""_tv);
        REQUIRE(toolMinf.explicitHeapFreeRatio);
    }

    SECTION("treats -XX:+AggressiveHeap as a non-G1 collector") {
        const auto args =
            java::detectJvmGcSelection({"-XX:+AggressiveHeap"}, ""_tv, ""_tv);
        REQUIRE(args.explicitGc);
        REQUIRE(args.explicitNonG1Gc);

        const auto env =
            java::detectJvmGcSelection({}, "-XX:+AggressiveHeap"_tv, ""_tv);
        REQUIRE(env.explicitGc);
        REQUIRE(env.explicitNonG1Gc);

        const auto cancelled = java::detectJvmGcSelection(
            {}, "-XX:+AggressiveHeap"_tv, "-XX:-AggressiveHeap"_tv);
        REQUIRE_FALSE(cancelled.explicitGc);
        REQUIRE_FALSE(cancelled.explicitNonG1Gc);
    }

    SECTION("adds no defaults when an options file is named") {
        const auto checkAll = [](const java::JvmGcSelection &sel) {
            REQUIRE(sel.explicitGc);
            REQUIRE(sel.explicitNonG1Gc);
            REQUIRE(sel.explicitHeapFreeRatio);
        };
        checkAll(java::detectJvmGcSelection({}, "-XX:Flags=/etc/jvm.flags"_tv,
                                            ""_tv));
        checkAll(java::detectJvmGcSelection({}, ""_tv,
                                            "-XX:Flags=/etc/jvm.flags"_tv));
        checkAll(
            java::detectJvmGcSelection({"-XX:Flags=jvm.flags"}, ""_tv, ""_tv));
        checkAll(java::detectJvmGcSelection({"-XX:VMOptionsFile=jvm.opts"},
                                            ""_tv, ""_tv));

        std::vector<Text> options;
        java::appendJvmGcDefaults(
            options, java::detectJvmGcSelection(
                         {}, "-XX:Flags=/etc/jvm.flags"_tv, ""_tv));
        REQUIRE(options == std::vector<Text>{"-Xmx5000m"});
    }

    SECTION("tracks each collector's on/off state, not the last option") {
        // A non-G1 collector turned on and off again selects nothing
        const auto cancelled = java::detectJvmGcSelection(
            {}, ""_tv, "-XX:+UseSerialGC -XX:-UseSerialGC"_tv);
        REQUIRE_FALSE(cancelled.explicitGc);
        REQUIRE_FALSE(cancelled.explicitNonG1Gc);

        // G1 chosen, a cancelled non-G1 choice keeps the G1 periodic defaults
        const auto g1Kept = java::detectJvmGcSelection(
            {}, "-XX:+UseG1GC"_tv, "-XX:+UseSerialGC -XX:-UseSerialGC"_tv);
        REQUIRE(g1Kept.explicitGc);
        REQUIRE_FALSE(g1Kept.explicitNonG1Gc);

        // Explicitly disabling G1 still counts as a non-G1 choice
        const auto g1Off = java::detectJvmGcSelection(
            {"-XX:+UseSerialGC", "-XX:-UseSerialGC"}, "-XX:-UseG1GC"_tv, ""_tv);
        REQUIRE(g1Off.explicitGc);
        REQUIRE(g1Off.explicitNonG1Gc);
    }
}

}  // namespace rocketride::java
