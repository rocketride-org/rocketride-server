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

TEST_CASE("util::Vars") {
    SECTION("JSON expand") {
        util::Vars vars;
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
        util::Vars vars;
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
        util::Vars vars;
        vars.add("var", " replaced ");

        REQUIRE(vars.expand("foo%%%var%bar") == "foo% replaced bar");
        REQUIRE(vars.expand("foo%var%%%bar") == "foo replaced %bar");
        REQUIRE(vars.expand("foo%var%%bar") == "foo replaced %bar");
        REQUIRE(vars.expand("foo%%%var%%%bar") == "foo% replaced %bar");
    }

    SECTION("BackToBackVars") {
        util::Vars vars;
        vars.add("var", " replaced ");
        vars.add("cat", "bingo ");

        // Back to back vars share a %
        REQUIRE(vars.expand("foo%var%cat%dog") == "foo replaced cat%dog");

        // Back to back vars have their own %
        REQUIRE(vars.expand("foo%var%%cat%dog") == "foo replaced bingo dog");
    }

    SECTION("NoRecursion") {
        util::Vars vars;
        vars.add("cat", "bingo");
        vars.add("mouse", "at%");
        vars.add("dog", "hog%");

        // Replacement would cause previous % to begin an alias
        REQUIRE(vars.expand("%c%mouse%") == "%cat%");

        // Replacement would cause next % to end an alias
        REQUIRE(vars.expand("foo%dog%cat%") == "foohog%cat%");
    }

    SECTION("NotAllPercentsAreVars") {
        util::Vars vars;

        // Not all %-wrapped strings are aliases
        vars.add("foo", "rock ");
        vars.add("cat", " stone ");
        REQUIRE(vars.expand("%foo%bar%var%cat%dog%mouse%") ==
                "rock bar%var stone dog%mouse%");
    }

    // NOTE FOR ANYONE ADDING TO THE TWO SECTIONS BELOW: do not call the full
    // expansion (expand / expandInplace) on a `$ENV[...]` naming a key that
    // is not set in this process. expandEnvInplace asserts on an unset key
    // with the always-on ASSERTD_MSG, which aborts the test binary rather
    // than failing a case. Both sections below are written to stay clear of
    // that: one never reaches the environment step, and the other is stopped
    // before it by the empty-table guard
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
