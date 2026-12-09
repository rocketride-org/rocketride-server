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

//-----------------------------------------------------------------------------
// AND THE SAME RULE OVER A TASK'S TEXT, PASS BY PASS
//
// envMacroAt above reads a tree, which is already one substitution too late:
// the engine substitutes %name% and expands $ENV[...] in the SAME call, so a
// macro that only exists once a %name% is substituted has been read from the
// environment before any tree exists to walk. refuseEnvMacroInText runs the
// one matcher again after each pass the engine makes, which is what these
// cases pin - whether this engine is hosted is its command line's business
// and not a case's, so they drive the rule and not refuseHostedEnvMacro
//-----------------------------------------------------------------------------
TEST_CASE("task::refuseEnvMacroInText refuses a macro that a pass would make") {
    // The engine's own vars are process-wide: taken by value and put back, so
    // a case that needs one does not leak it into the next
    const util::Vars engineVars = ::engine::config::vars();

    SECTION("as written, naming the member - including under vars itself") {
        // THE BYPASS THIS CASE EXISTS FOR: a $ENV[...] in a vars VALUE is
        // read by Vars::add during json::parse's bootstrap, so by the time
        // executeTask walks the tree the literal is gone and there is
        // nothing left to refuse. Caught here because this runs first
        auto ccode = task::refuseEnvMacroInText(
            R"({"vars": {"k": "$ENV[SECRET]"}, "config": {"key": "%k%"}})");
        REQUIRE_ERROR(ccode, Ec::InvalidParam, "vars.k");
        // And never what it held
        REQUIRE_FALSE(ccode.message().contains("SECRET]"));
    }

    SECTION("once the task's OWN vars block is substituted") {
        // Two spellings of the same trick: the macro is split at a different
        // place each time, and neither text contains "$env[" as written
        SECTION("split inside the word") {
            REQUIRE_ERROR(
                task::refuseEnvMacroInText(
                    R"({"vars": {"t": ""}, "config": {"k": "$E%t%NV[SECRET]"}})"),
                Ec::InvalidParam, "vars");
        }
        SECTION("the whole head supplied by the var") {
            REQUIRE_ERROR(
                task::refuseEnvMacroInText(
                    R"({"vars": {"t": "$ENV"}, "config": {"k": "%t%[SECRET]"}})"),
                Ec::InvalidParam, "vars");
        }
    }

    SECTION("once THIS ENGINE's vars are substituted") {
        // The other bypass: the task names no var of its own, and leans on
        // one of the engine's - %trace% is in every engine's table
        ::engine::config::vars().add("trace", "");
        auto ccode = task::refuseEnvMacroInText(
            R"({"config": {"k": "$E%trace%NV[SECRET]"}})");
        ::engine::config::vars() = engineVars;
        REQUIRE_ERROR(ccode, Ec::InvalidParam, "this engine's vars");
    }

    SECTION("split across a vars value and the body") {
        // Neither half is the macro and neither half is in the same string:
        // the tree walk cannot see this one at all, and the text pass does
        REQUIRE_ERROR(
            task::refuseEnvMacroInText(
                R"({"vars": {"head": "$EN"}, "config": {"k": "%head%V[SECRET]"}})"),
            Ec::InvalidParam, "vars");
    }

    SECTION("a task that no pass can turn into the macro is let through") {
        REQUIRE_NO_ERROR(task::refuseEnvMacroInText(
            R"({"vars": {"n": "7"}, "config": {"k": "%n% plain"}})"));
        // A %name% the task never defines stays as written, and "$ENV"
        // without a bracket is not the macro however it was assembled
        REQUIRE_NO_ERROR(task::refuseEnvMacroInText(
            R"({"config": {"k": "%undefined% $ENV"}})"));
    }

    SECTION("text that is not JSON is left to the caller's own parse") {
        // Refusing it here would give it this sentence instead of the parse
        // error it has earned, and it carries no macro either way
        REQUIRE_NO_ERROR(task::refuseEnvMacroInText("not json at all"));
    }

    // Put the engine's table back whichever section ran: only one section
    // adds to it, and it restores it itself before its REQUIREs so a failing
    // assertion cannot leave the table changed for the next case
    ::engine::config::vars() = engineVars;
}
