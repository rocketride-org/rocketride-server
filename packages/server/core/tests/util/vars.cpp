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

namespace rocketride::util {

TEST_CASE("util::Vars") {
    SECTION("JSON expand") {
        Vars vars;
        vars.add("includepath", "c:/");
        vars.add("anotherincludepath", "D:/");
        vars.add("YetAnotherIncludePath", "E:/");

        auto res = *json::parse(R"(
				{
					"command": "scan",
					"config": {
						"includePaths": [
							"%IncludePath%",
							"%AnotherIncludePath%",
							"%YetAnotherIncludePath%"
						],
						"output": "dataNet://scan/data/scan?host=10.0.0.81&port=9745"
					}
				}
			)");
        res.expandTree(vars);

        REQUIRE(res["config"]["includePaths"].size() == 3);
        REQUIRE(res["config"]["includePaths"][0] == "c:/");
        REQUIRE(res["config"]["includePaths"][1] == "D:/");
        REQUIRE(res["config"]["includePaths"][2] == "E:/");
    }

    SECTION("Escaped") {
        Vars vars;
        vars.add("var", "replaced");

        REQUIRE(vars.expand("%var%") == "replaced");
        REQUIRE(vars.expand(R"(text\%var%)") == R"(text\replaced)");
        REQUIRE(vars.expand(R"(\%var%)") == R"(\replaced)");
        REQUIRE(vars.expand(R"(\\%var%)") == R"(\\replaced)");
        REQUIRE(vars.expand(R"(\\\%var%)") == R"(\\\replaced)");
        REQUIRE(vars.expand(R"(\\\\%var%)") == R"(\\\\replaced)");
        REQUIRE(vars.expand(R"(%var%\)") == R"(replaced\)");

        // the same as above, but with `%var` instead of `%var%
        REQUIRE(vars.expand("%var") == "%var");
        REQUIRE(vars.expand(R"(text\%var)") == R"(text\%var)");
        REQUIRE(vars.expand(R"(\%var)") == R"(\%var)");
        REQUIRE(vars.expand(R"(\\%var)") == R"(\\%var)");
        REQUIRE(vars.expand(R"(\\\%var)") == R"(\\\%var)");
        REQUIRE(vars.expand(R"(\\\\%var)") == R"(\\\\%var)");
        REQUIRE(vars.expand(R"(%var\)") == R"(%var\)");
    }

    SECTION("MultipleDelims") {
        Vars vars;
        vars.add("var", " replaced ");

        REQUIRE(vars.expand("foo%%%var%bar") == "foo% replaced bar");
        REQUIRE(vars.expand("foo%var%%%bar") == "foo replaced %bar");
        REQUIRE(vars.expand("foo%var%%bar") == "foo replaced %bar");
        REQUIRE(vars.expand("foo%%%var%%%bar") == "foo% replaced %bar");
    }

    SECTION("BackToBackVars") {
        Vars vars;
        vars.add("var", " replaced ");
        vars.add("cat", "bingo ");

        // Back to back vars share a %
        REQUIRE(vars.expand("foo%var%cat%dog") == "foo replaced cat%dog");

        // Back to back vars have their own %
        REQUIRE(vars.expand("foo%var%%cat%dog") == "foo replaced bingo dog");
    }

    SECTION("NoRecursion") {
        Vars vars;
        vars.add("cat", "bingo");
        vars.add("mouse", "at%");
        vars.add("dog", "hog%");

        // Replacement would cause previous % to begin an alias
        REQUIRE(vars.expand("%c%mouse%") == "%cat%");

        // Replacement would cause next % to end an alias
        REQUIRE(vars.expand("foo%dog%cat%") == "foohog%cat%");
    }

    SECTION("NotAllPercentsAreVars") {
        Vars vars;

        // Not all %-wrapped strings are aliases
        vars.add("foo", "rock ");
        vars.add("cat", " stone ");
        REQUIRE(vars.expand("%foo%bar%var%cat%dog%mouse%") ==
                "rock bar%var stone dog%mouse%");
    }

    // The note that used to sit here warned against expanding a $ENV[...]
    // whose key is not set, because that aborted the test binary through an
    // always-on assertion. That is what this change removes, and the
    // sections below now drive it on purpose
    SECTION("the %name% step alone does not read the environment") {
        // expandVarsInplace is the substitution without the environment
        // expansion that normally follows it in the same call. A caller that
        // has to see what a substitution WOULD produce - the hosted engine's
        // refusal of $ENV[...] - needs the text one step before it is read,
        // and this is that step.
        //
        // So the macro is FORMED here and deliberately not expanded: the
        // result is the macro as text, not the value of SOME_KEY, and that
        // is true whether or not SOME_KEY exists
        util::Vars vars;
        vars.add("part", "ENV");

        Text text{"$%part%[SOME_KEY]"};
        vars.expandVarsInplace(text);
        REQUIRE(text == "$ENV[SOME_KEY]");
    }

    SECTION("an UNSET key leaves the text and does not abort") {
        // This section could not exist before: expandEnvInplace guarded an
        // unset key with the always-on ASSERTD_MSG, so running it aborted
        // the process - the test binary here, and a release engine with
        // every task in it in production.
        //
        // The name is chosen to be absent rather than trusted to be: a
        // random suffix no environment carries
        util::Vars vars;
        vars.add("anything", "1");

        const Text reference{"$ENV[RR_NOT_SET_7f3a1c00]"};
        REQUIRE(vars.expand(reference) == reference);
    }

    SECTION("a multi-key form expands only when EVERY key is set") {
        // THE SET KEY IS ONE THIS SECTION SETS. It used to name PATH, on
        // the reasoning that every environment carries one - and the
        // section failed, because plat::env reads a variable through a
        // 1024-byte buffer and returns NOTHING when the value is longer
        // (plat/api.hpp: `res && res < sizeof(buffer)` is false when
        // GetEnvironmentVariableA answers with the size it needs). A
        // Windows PATH is routinely longer than that - 1451 characters on
        // the machine this first ran on - so PATH read as unset, every key
        // counted as missing, and the rule under test fired correctly on a
        // variable that was simply not readable.
        //
        // That truncation is worth knowing about beyond this case, and it
        // is not this change's to fix. What the section needs is a variable
        // whose value it chose, which is also what makes it independent of
        // whatever the machine's environment happens to hold
        util::Vars vars;
        vars.add("anything", "1");

        plat::setEnv("RR_TEST_MULTIKEY_SET", "set-value");
        REQUIRE(plat::env("RR_TEST_MULTIKEY_SET") == "set-value");

        // One set, one not: nothing is expanded, so the form never yields a
        // partial concatenation. The text is left exactly as written
        const Text partly{"$ENV[RR_TEST_MULTIKEY_SET,RR_NOT_SET_7f3a1c00]"};
        REQUIRE(vars.expand(partly) == partly);

        // And a single key that IS set still expands, so this section cannot
        // pass by the expansion having stopped working altogether
        const Text whole{"$ENV[RR_TEST_MULTIKEY_SET]"};
        REQUIRE(vars.expand(whole) == "set-value");
    }

    SECTION("A LONG VALUE NOW EXPANDS, where the read used to lose it") {
        // THE ROW THIS SECTION EXISTS FOR. The Windows read took a value
        // only when it fit a 1024-byte buffer, so a longer one read as
        // unset: `$ENV[PATH]` was left as written on a machine whose PATH
        // is 1,451 characters, and the task was failed saying no value was
        // set for it. The value is set here rather than borrowed from the
        // machine, so the section says the same thing on any environment
        util::Vars vars;
        vars.add("anything", "1");

        for (const size_t length : {size_t(1023), size_t(1024), size_t(4096)}) {
            INFO("length " << length);
            const Text written(length, 'z');
            plat::setEnv("RR_TEST_LONG_VALUE", written);

            REQUIRE(vars.expand(Text{"$ENV[RR_TEST_LONG_VALUE]"}) == written);

            // And with a tail, since the trailing items are spliced back on
            // after the value and a long one must not displace them
            REQUIRE(vars.expand(Text{"$ENV[RR_TEST_LONG_VALUE]/models"})
                    == _ts(written, "/models"));
        }
    }

    SECTION("a long value expands in a multi-key form too") {
        // Both halves concatenated, so nothing about the length changes
        // what the list form means
        util::Vars vars;
        vars.add("anything", "1");

        const Text first(2000, 'a');
        const Text second(2000, 'b');
        plat::setEnv("RR_TEST_LONG_A", first);
        plat::setEnv("RR_TEST_LONG_B", second);

        REQUIRE(vars.expand(Text{"$ENV[RR_TEST_LONG_A,RR_TEST_LONG_B]"})
                == _ts(first, second));
    }

    SECTION("a key set to NOTHING is missing, in a multi-key form") {
        // THE EXACT INPUT A REVIEWER FOUND, and the platforms used to
        // disagree about it. The per-key test was `!plat::env(key)`,
        // which is false for an empty value everywhere; reading the
        // answer of the newer envValue alone made a variable set to ""
        // count as PRESENT on POSIX, where getenv hands back an empty
        // string rather than nothing - so `$ENV[A,B]` with A="" and
        // B="x" expanded to "x" on Linux and was still refused on
        // Windows, from one pipeline on two machines.
        //
        // One rule for both, and the rule it always had: a key with
        // nothing in it cannot contribute to a concatenation, so the
        // whole form is left exactly as written
        util::Vars vars;
        vars.add("anything", "1");

        plat::setEnv("RR_TEST_EMPTY_A", "");
        plat::setEnv("RR_TEST_SET_B", "x");

        const Text both{"$ENV[RR_TEST_EMPTY_A,RR_TEST_SET_B]"};
        REQUIRE(vars.expand(both) == both);

        // The other order too, so it is the key's emptiness that
        // decides and not where it sits in the list
        const Text reversed{"$ENV[RR_TEST_SET_B,RR_TEST_EMPTY_A]"};
        REQUIRE(vars.expand(reversed) == reversed);

        // And a single empty key is left as written as well, which the
        // empty-result test already covered - asserted here so the two
        // forms are seen to agree
        const Text alone{"$ENV[RR_TEST_EMPTY_A]"};
        REQUIRE(vars.expand(alone) == alone);
    }

    SECTION("the trailing items of the list survive a refusal") {
        // `$ENV[KEY]tail` keeps its tail when the expansion proceeds, so a
        // refusal must not eat it either
        util::Vars vars;
        vars.add("anything", "1");

        const Text withTail{"$ENV[RR_NOT_SET_7f3a1c00]/models"};
        REQUIRE(vars.expand(withTail) == withTail);
    }

    SECTION("an empty table expands nothing, the environment included") {
        // The guard inside expandInplace, which is NOT redundant with the one
        // inside expandVarsInplace: an empty var set has always meant that
        // nothing at all is expanded here. Were the full call to run its
        // environment step on an empty table, it would read $ENV[...] where
        // it never has - a widening of exactly the behaviour a hosted engine
        // refuses, and reachable by any config that carries no vars block
        util::Vars none;
        REQUIRE_FALSE(bool(none));

        REQUIRE(none.expand("$ENV[SOME_KEY]") == "$ENV[SOME_KEY]");
        REQUIRE(none.expand("%anything%") == "%anything%");
    }
}

}  // namespace rocketride::util
