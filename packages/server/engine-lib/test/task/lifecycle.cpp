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
class LifecycleTask final : public task::ITask {
public:
    LifecycleTask() : ITask({{}, json::Value()}) {}

    Error beginError;
    Error execError;
    Error endError;
    int begins = 0;
    int executions = 0;
    int ends = 0;

protected:
    Error beginTask() noexcept override {
        ++begins;
        return beginError;
    }
    Error exec() noexcept override {
        ++executions;
        return execError;
    }
    Error endTask() noexcept override {
        ++ends;
        return endError;
    }
};
}  // namespace

TEST_CASE("task::execute always ends a successfully begun task") {
    LifecycleTask task;

    SECTION("success") {}
    SECTION("execution failed") {
        task.execError = APERR(Ec::Failed, "Execution failed");
    }
    SECTION("execution cancelled") {
        task.execError = APERR(Ec::Cancelled, "Execution cancelled");
    }
    SECTION("teardown failed") {
        task.endError = APERR(Ec::InvalidParam, "Teardown failed");
    }
    SECTION("execution error takes precedence over teardown error") {
        task.execError = APERR(Ec::Cancelled, "Execution cancelled");
        task.endError = APERR(Ec::InvalidParam, "Teardown failed");
    }

    auto expected = task.execError || task.endError;
    auto result = task.execute();
    REQUIRE(result.code() == expected.code());
    REQUIRE(task.begins == 1);
    REQUIRE(task.executions == 1);
    REQUIRE(task.ends == 1);
}

TEST_CASE("task::execute does not end a task that failed to begin") {
    LifecycleTask task;
    task.beginError = APERR(Ec::Failed, "Initialization failed");
    auto result = task.execute();
    REQUIRE(result.code() == task.beginError.code());
    REQUIRE(task.begins == 1);
    REQUIRE(task.executions == 0);
    REQUIRE(task.ends == 0);
}

//-----------------------------------------------------------------------------
// WHAT COUNTS AS SPELLING THE ENGINE'S $ENV[...] MACRO IN A TASK
//
// A hosted engine refuses a task whose JSON holds it, rather than expanding
// it into whatever the platform left in the task's environment. The rule
// pinned here is what counts as holding it; whether this engine is hosted is
// read from its command line, which a case does not change
//-----------------------------------------------------------------------------
TEST_CASE("task::envMacroAt finds the macro wherever a task could carry it") {
    const auto found = [](TextView body) {
        auto parsed = json::parseData(body);
        REQUIRE_NO_ERROR(parsed);
        Text where;
        const bool held = task::envMacroAt(*parsed, where);
        return std::make_pair(held, where);
    };

    SECTION("a plain value, and the path names it") {
        auto [held, where] = found(R"({"config": {"key": "$ENV[OPENAI_KEY]"}})");
        REQUIRE(held);
        REQUIRE(where == "config.key");
    }

    SECTION("in any case, because the engine's own trigger is one spelling") {
        REQUIRE(found(R"({"a": "$env[x]"})").first);
        REQUIRE(found(R"({"a": "$Env[x]"})").first);
        REQUIRE(found(R"({"a": "$ENV[x]"})").first);
    }

    SECTION("not only at the start of the value") {
        REQUIRE(found(R"({"a": "prefix $ENV[x] suffix"})").first);
    }

    SECTION("a member's NAME as well as its value") {
        auto [held, where] = found(R"({"$ENV[x]": "harmless"})");
        REQUIRE(held);
        REQUIRE(where == "$ENV[x]");
    }

    SECTION("inside an array, with the index in the path") {
        auto [held, where] = found(R"({"args": ["--flag", "$ENV[x]"]})");
        REQUIRE(held);
        REQUIRE(where == "args.1");
    }

    SECTION("at any depth") {
        auto [held, where] =
            found(R"({"a": {"b": {"c": [{"d": "$ENV[x]"}]}}})");
        REQUIRE(held);
        REQUIRE(where == "a.b.c.0.d");
    }

    SECTION("a task that does not carry it is not refused") {
        REQUIRE_FALSE(found(R"({"config": {"key": "plain", "n": 7}})").first);
        // The engine's OTHER macro form is not this rule's business: %name%
        // is substituted from the engine's own table, not from the
        // environment
        REQUIRE_FALSE(found(R"({"config": {"key": "%trace%"}})").first);
        // Nor is a mention that cannot expand: no bracket
        REQUIRE_FALSE(found(R"({"config": {"key": "$ENV"}})").first);
    }

    SECTION("the first place is the one named, so the sentence is one path") {
        auto [held, where] =
            found(R"({"a": "$ENV[x]", "b": "$ENV[y]"})");
        REQUIRE(held);
        REQUIRE(where == "a");
    }
}
