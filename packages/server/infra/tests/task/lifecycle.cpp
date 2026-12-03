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

namespace rocketride::task {

namespace {
class LifecycleTask final : public ITask {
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

    // AN "ESCAPED" INPUT MUST REALLY HOLD THE ESCAPE. These two assertions
// are the case's own guard: the first fails if the backslash sequence is
// gone, the second if the plain spelling is there instead. Four inputs
// here once claimed to be escaped and held plain text, so the claim is
// now checked rather than written in a section name.
//
// The sequence is built from a character code, because a literal
// backslash-u in a source edit is exactly what went missing before
static TextView escaped(TextView input) {
    const Text sequence = _ts(Text(1, char(92)), "u0024");
    REQUIRE(Text{input}.contains(sequence));
    REQUIRE_FALSE(Text{input}.contains("$ENV["));
    return input;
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
    const util::Vars engineVars = ::rocketride::config::vars();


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

    SECTION("escaped, which is why the checks are made on the tree") {
        // A JSON ESCAPE IN THE MACRO'S OWN LETTERS. The bytes are never the
        // macro and never become it; the decoded string this parses to is
        // "$ENV[SECRET]" and is the macro exactly. Anything that reads the
        // task's TEXT walks past this, which is why every pass here reads a
        // tree - the same object the engine substitutes over
        auto ccode = task::refuseEnvMacroInText(
            escaped(R"({"config": {"k": "\u0024ENV[SECRET]"}})"));
        REQUIRE_ERROR(ccode, Ec::InvalidParam, "config.k");
    }

    SECTION("once the task's OWN vars block is substituted") {
        // Three spellings of one trick: the macro is assembled by a
        // substitution, so no spelling of it is present until the engine's
        // own pass has run
        SECTION("split inside the word") {
            REQUIRE_ERROR(
                task::refuseEnvMacroInText(
                    R"({"vars": {"t": ""}, "config": {"k": "$E%t%NV[SECRET]"}})"),
                Ec::InvalidParam, "the task's own vars");
        }
        SECTION("the whole head supplied by the var") {
            REQUIRE_ERROR(
                task::refuseEnvMacroInText(
                    R"({"vars": {"t": "$ENV"}, "config": {"k": "%t%[SECRET]"}})"),
                Ec::InvalidParam, "the task's own vars");
        }
        SECTION("split inside the word AND escaped") {
            // Both tricks at once: the substitution hides it from a reader
            // of the decoded string, and the escape hides it from a reader
            // of the bytes. The only place it is visible is the decoded
            // tree AFTER the substitution, which is where this looks
            REQUIRE_ERROR(
                task::refuseEnvMacroInText(
                    escaped(R"({"vars": {"t": ""}, "config": {"k": "\u0024E%t%NV[SECRET]"}})")),
                Ec::InvalidParam, "the task's own vars");
        }
    }

    SECTION("once THIS ENGINE's vars are substituted") {
        // The task names no var of its own and leans on one of the engine's
        // - %trace% is in every engine's table
        SECTION("plain") {
            ::rocketride::config::vars().add("trace", "");
            auto ccode = task::refuseEnvMacroInText(
                R"({"config": {"k": "$E%trace%NV[SECRET]"}})");
            ::rocketride::config::vars() = engineVars;
            REQUIRE_ERROR(ccode, Ec::InvalidParam, "this engine's vars");
        }
        SECTION("and escaped") {
            ::rocketride::config::vars().add("trace", "");
            auto ccode = task::refuseEnvMacroInText(
                escaped(R"({"config": {"k": "\u0024E%trace%NV[SECRET]"}})"));
            ::rocketride::config::vars() = engineVars;
            REQUIRE_ERROR(ccode, Ec::InvalidParam, "this engine's vars");
        }
    }

    SECTION("a vars value carrying a %name% of its own, formed across BOTH passes") {
        // Vars::add does not substitute into a value, so "%trace%" survives
        // in the table: the task's pass puts it into the string and the
        // engine's pass substitutes it. Two passes to form one macro, which
        // is exactly what the engine's two passes produce - and the reason
        // the chain here is those two in that order rather than a loop
        ::rocketride::config::vars().add("trace", "");
        auto ccode = task::refuseEnvMacroInText(
            R"({"vars": {"head": "$E%trace%NV"}, "config": {"k": "%head%[SECRET]"}})");
        ::rocketride::config::vars() = engineVars;
        REQUIRE_ERROR(ccode, Ec::InvalidParam, "this engine's vars");
    }

    SECTION("a macro built into a value from a vars value") {
        REQUIRE_ERROR(
            task::refuseEnvMacroInText(
                R"({"vars": {"head": "$EN"}, "config": {"k": "%head%V[SECRET]"}})"),
            Ec::InvalidParam, "the task's own vars");
    }

    SECTION("a member NAME, which no pass can reach and so is pass 1's alone") {
        // expandTree substitutes into string VALUES only and never into a
        // key, so a name can carry nothing but a literal spelling - escaped
        // or not, since the tree is decoded. Pass 1 is the only check that
        // ever sees it, which is why this is asserted here rather than left
        // to the passes
        REQUIRE_ERROR(task::refuseEnvMacroInText(
                          R"({"$ENV[SECRET]": "harmless"})"),
                      Ec::InvalidParam, "$ENV[SECRET]");
    }

    SECTION("a task that no pass can turn into the macro is let through") {
        REQUIRE_NO_ERROR(task::refuseEnvMacroInText(
            R"({"vars": {"n": "7"}, "config": {"k": "%n% plain"}})"));
        // A %name% the task never defines stays as written, and "$ENV"
        // without a bracket is not the macro however it was assembled
        REQUIRE_NO_ERROR(task::refuseEnvMacroInText(
            R"({"config": {"k": "%undefined% $ENV"}})"));
    }

    SECTION("text that does not parse is REFUSED, not waved through") {
        // json::parse reads a text with the same Value::parse call, so such
        // a text would have failed there too - but a refusal that holds only
        // because two parsers agree is resting on something this function
        // cannot see. It fails closed instead
        REQUIRE_ERROR(task::refuseEnvMacroInText("not json at all"),
                      Ec::InvalidParam, "does not parse");
    }

    // Put the engine's table back whichever section ran: only one section
    // adds to it, and it restores it itself before its REQUIREs so a failing
    // assertion cannot leave the table changed for the next case
    ::rocketride::config::vars() = engineVars;
}

//-----------------------------------------------------------------------------
// AN UNSET VARIABLE FAILS ITS TASK, AND NOTHING ELSE
//
// expandEnvInplace used to guard an unset key with ASSERTD_MSG, the always-on
// form: in a release engine one misspelled variable name in one task's
// configuration called std::abort() and took the process down with every
// other task running in it. It now leaves the text exactly as written and
// records the key's name, and the task that carries it is failed here.
//
// ANCHORED, not the wider matcher the hosted refusal uses: this is exactly
// what the engine tried and failed to expand. A note that mentions the macro
// in prose, or a value carrying it mid-string, is not something the engine
// tried to expand and must keep running.
//-----------------------------------------------------------------------------
TEST_CASE("task::a macro the expansion could not read fails that task") {
    const auto failure = [](TextView body) {
        auto parsed = json::parseData(body);
        REQUIRE_NO_ERROR(parsed);
        // The expansion the engine makes, with an unset key in it
        parsed->expandTree(::rocketride::config::vars());
        return *parsed;
    };

    SECTION("the sentence names the member and the key, never a value") {
        auto tree = failure(
            R"({"config": {"apikey": "$ENV[RR_NOT_SET_7f3a1c00]"}})");
        Text where, key;
        REQUIRE(task::unexpandedEnvAt(tree, where, key));
        REQUIRE(where == "config.apikey");
        REQUIRE(key == "RR_NOT_SET_7f3a1c00");
    }

    SECTION("at any depth, and inside an array") {
        auto tree = failure(
            R"({"a": {"b": [{"c": "$ENV[RR_NOT_SET_7f3a1c00]"}]}})");
        Text where, key;
        REQUIRE(task::unexpandedEnvAt(tree, where, key));
        REQUIRE(where == "a.b.0.c");
    }

    SECTION("ONLY what the engine tried to expand") {
        // The anchored trigger, which is the whole reason this is not the
        // hosted refusal's wider matcher. None of these is something the
        // engine tried to expand, and all of them run today
        for (auto body : {
                 R"({"note": "set $ENV[HOME] before running"})",
                 R"({"note": "costs $ENV"})",
                 R"({"note": "$ENV[unclosed"})",
             }) {
            auto tree = failure(body);
            Text where, key;
            REQUIRE_FALSE(task::unexpandedEnvAt(tree, where, key));
        }
    }

    SECTION("the key text is BOUNDED, because a sentence travels further") {
        // On a hosted engine the text between the brackets is a tenant's,
        // of any length and any content, and an error sentence goes further
        // than a log line. The same helper bounds both, so the two cannot
        // drift into different ideas of what is safe to print
        REQUIRE(util::printableEnvKeys("RR_ONE,RR_TWO"));
        REQUIRE_FALSE(util::printableEnvKeys("a secret sentence with spaces"));
        REQUIRE_FALSE(util::printableEnvKeys(Text(200, 'A')));
        REQUIRE_FALSE(util::printableEnvKeys(""));

        // And the names the check hands back are still the names, so a
        // bounded sentence is the only thing that changes
        auto tree = failure(
            R"({"config": {"apikey": "$ENV[RR_NOT_SET_7f3a1c00]"}})");
        Text where, key;
        REQUIRE(task::unexpandedEnvAt(tree, where, key));
        REQUIRE(util::printableEnvKeys(key));
    }

    SECTION("a task whose macros all expanded is not failed") {
        auto tree = failure(R"({"config": {"k": "plain", "n": 7}})");
        Text where, key;
        REQUIRE_FALSE(task::unexpandedEnvAt(tree, where, key));
    }
}

//-----------------------------------------------------------------------------
// THE DOUBLED PERCENT, WHICH NO CHECK CATCHES AND THE LATCH DOES
//
// `$E%%trace%%NV[X]` is the fourth route found in review. The %name% loop
// collapses `%%` to one `%` WITHOUT substituting, so a check that runs the
// engine's own substitution sees `$E%trace%NV[X]` - no macro - and passes it.
// A later, separate expansion of that one field (the batch task's pipeline, a
// node's own call through engLib.expand) then substitutes %trace% and reads
// the environment.
//
// It is pinned here as what the CHECKS do, which is let it through, so the
// reason the latch exists is written next to the proof that it is needed.
// That the environment is then not read is the latch's own case below, and on
// a hosted engine it is proven by running one.
//-----------------------------------------------------------------------------
TEST_CASE("task::the doubled percent passes every check, which is why the latch exists") {
    const util::Vars engineVars = ::rocketride::config::vars();
    ::rocketride::config::vars().add("trace", "");

    const auto doubled =
        R"({"config": {"k": "$E%%trace%%NV[SECRET]"}})";

    // Both checks let it through: there is no spelling of the macro in the
    // text as written, and the engine's own substitution does not make one
    auto text = task::refuseEnvMacroInText(doubled);
    auto parsed = json::parseData(doubled);
    REQUIRE_NO_ERROR(parsed);
    auto tree = task::refuseEnvMacroInTree(*parsed, true);
    ::rocketride::config::vars() = engineVars;

    REQUIRE_NO_ERROR(text);
    REQUIRE_NO_ERROR(tree);

    // And what the %name% loop really does to it, which is the whole reason:
    // one percent left, nothing substituted, so the macro appears only when
    // something expands that field a second time
    util::Vars vars;
    vars.add("trace", "");
    Text collapsed{"$E%%trace%%NV[SECRET]"};
    vars.expandVarsInplace(collapsed);
    REQUIRE(collapsed == "$E%trace%NV[SECRET]");
}

//-----------------------------------------------------------------------------
// THE LATCH: SEALED, THE ENVIRONMENT IS NOT READ BY ANY CALLER
//
// Every route ends in one function, util::Vars expandEnvInplace, reached from
// eleven callers - two of them on threads a task cannot promise to reach (a
// node's own path expansion, and engLib.expand, bound into every node's
// Python). So the guarantee is in that function and asks one process-wide
// latch, which a hosted engine sets at the end of its own start.
//
// These sections drive the sealed behaviour directly. Whether an engine is
// hosted, and therefore whether it seals, is its command line's business and
// is proven by running one.
//-----------------------------------------------------------------------------
TEST_CASE("util::a sealed environment is not read, whoever asks") {
    // The latch is one way and process wide, so a case must not set it: it
    // would seal every later case in this binary. What is driven here is the
    // behaviour BEHIND it, through the same function, by asking whether this
    // process is sealed and asserting the matching half
    const bool sealed = app::environmentSealed();

    util::Vars vars;
    vars.add("part", "ENV");

    SECTION("the %name% step is untouched either way") {
        // The seal blocks only the environment read. Every legitimate
        // expansion after a hosted engine's start is a %name%, which is why
        // sealing costs nothing
        Text text{"$%part%[SOME_KEY]"};
        vars.expandVarsInplace(text);
        REQUIRE(text == "$ENV[SOME_KEY]");
    }

    SECTION("a macro is left exactly as written, or expanded, by the latch") {
        // expand() takes its argument BY VALUE and returns the result, so
        // the answer is what it hands back - not what was passed in. An
        // earlier version discarded the return and compared the input with
        // a copy of itself, which was true either way.
        //
        // THE KEY IS ONE THIS SECTION SETS ITSELF, and that is not a
        // convenience. An unset key reaches an always-on assertion inside
        // expandEnvInplace ("Invalid env added to vars") that calls
        // std::abort, so a section expanding one does not fail - it takes
        // the whole test binary down, which is what it did in the full run
        // while passing under a filter that does not match this case's
        // name. Removing that assertion is a separate change; this section
        // is about the latch, so it uses a key that exists and leaves the
        // unset path to the change that fixes it
        const Text name{"RR_TEST_LATCH_PROBE"};
        plat::setEnv(name, "probe-value");

        const Text before{"$ENV[RR_TEST_LATCH_PROBE]"};
        const Text after = vars.expand(before);

        if (sealed) {
            // Left as written: not emptied, because a value written
            // expecting a secret and silently given nothing is a pipeline
            // that runs on nothing
            REQUIRE(after == before);
        } else {
            // Unsealed, this process reads its environment as it always
            // has - asserted, rather than merely not crashing, so the
            // section says something on the engine every developer runs
            REQUIRE(after == "probe-value");
        }
    }

    SECTION("the length of the value changes nothing about the seal") {
        // The read now reports a value too long apart from one that is not
        // set, and a hosted engine must not start reading long values as a
        // side effect of that. The seal is asked about the READ, before any
        // value or any length is looked at, so a long value is left exactly
        // as written on a sealed engine and expands whole on an unsealed
        // one - the same two answers as the short value above
        const Text written(4096, 'q');
        plat::setEnv("RR_TEST_LATCH_LONG", written);

        const Text before{"$ENV[RR_TEST_LATCH_LONG]"};
        const Text after = vars.expand(before);

        if (sealed)
            REQUIRE(after == before);
        else
            REQUIRE(after == written);
    }
}

//-----------------------------------------------------------------------------
// THE SAME RULE ON A TASK THAT CAME AS A TREE
//
// A task does not always arrive as text: the `exec` task builds a tree per
// batch and calls executeTask directly, so it passes through no door. The
// backstop there used to read the tree for a LITERAL spelling only, and the
// next line substitutes this engine's vars and expands the environment in one
// pass - so a tree holding "$E%name%NV[X]" passed the backstop and was
// expanded. That is the hole the doors had, on the door-less route.
//
// Both now call one function, which is what these sections drive. Whether the
// engine is hosted is its command line's business, so the ROUTE is proven by
// running a hosted engine on an exec task; the RULE is proven here.
//-----------------------------------------------------------------------------
TEST_CASE("task::refuseEnvMacroInTree refuses what a pass would make of a tree") {
    const util::Vars engineVars = ::rocketride::config::vars();

    const auto tree = [](TextView text) {
        auto parsed = json::parseData(text);
        REQUIRE_NO_ERROR(parsed);
        return *parsed;
    };

    SECTION("a literal spelling, as the old backstop already caught") {
        REQUIRE_ERROR(task::refuseEnvMacroInTree(
                          tree(R"({"config": {"k": "$ENV[SECRET]"}})"), false),
                      Ec::InvalidParam, "config.k");
    }

    SECTION("one THIS ENGINE's vars make, which the old backstop did not") {
        // The whole point of the change: red before it, because the tree as
        // given holds no spelling and the backstop looked no further
        ::rocketride::config::vars().add("trace", "");
        auto ccode = task::refuseEnvMacroInTree(
            tree(R"({"config": {"k": "$E%trace%NV[SECRET]"}})"), false);
        ::rocketride::config::vars() = engineVars;
        REQUIRE_ERROR(ccode, Ec::InvalidParam, "this engine's vars");
    }

    SECTION("escaped as well, since the tree holds decoded strings") {
        ::rocketride::config::vars().add("trace", "");
        auto ccode = task::refuseEnvMacroInTree(
            tree(escaped(R"({"config": {"k": "\u0024E%trace%NV[SECRET]"}})")), false);
        ::rocketride::config::vars() = engineVars;
        REQUIRE_ERROR(ccode, Ec::InvalidParam, "this engine's vars");
    }

    SECTION("THE EXEC ROUTE'S OWN SHAPE: a service merged out of user.json") {
        // What exec.hpp does per batch: it copies a whole service object out
        // of user.json into config.service. A macro anywhere in that section
        // is in the tree before executeTask is called, so it is refused -
        // and the sentence names the path in the MERGED tree, not the file
        ::rocketride::config::vars().add("trace", "");
        auto ccode = task::refuseEnvMacroInTree(
            tree(R"({"config": {"service": {"type": "rocketride.filesys",
                     "key": "$E%trace%NV[HOST_SECRET]"}}})"),
            false);
        ::rocketride::config::vars() = engineVars;
        REQUIRE_ERROR(ccode, Ec::InvalidParam, "config.service.key");
    }

    SECTION("a tree's OWN vars block is not substituted, so not refused") {
        // NOTHING bootstraps a tree's vars: json::parse does that for text,
        // and executeTask applies the engine's vars alone. So this tree is
        // let through, because the engine will never make the substitution
        // that would form the macro - refusing it would refuse a task over
        // something that does not happen.
        //
        // The same text WITH the task-vars pass is refused, which is the
        // positive control: the difference is the flag, not the text
        const auto carried =
            R"({"vars": {"t": ""}, "config": {"k": "$E%t%NV[SECRET]"}})";
        REQUIRE_NO_ERROR(task::refuseEnvMacroInTree(tree(carried), false));
        REQUIRE_ERROR(task::refuseEnvMacroInTree(tree(carried), true),
                      Ec::InvalidParam, "the task's own vars");
    }

    SECTION("a tree that no pass can turn into the macro is let through") {
        REQUIRE_NO_ERROR(task::refuseEnvMacroInTree(
            tree(R"({"config": {"k": "%undefined% $ENV"}})"), false));
    }

    ::rocketride::config::vars() = engineVars;
}

}  // namespace rocketride::task
