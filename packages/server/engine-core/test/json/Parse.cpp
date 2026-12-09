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

TEST_CASE("json::parse") {
    SECTION("Vars") {
        auto testStr = R"({
			"vars": { "addr": "&host=10.0.0.81&port=9745" },
			"output": "dataNet://index_rqu/data/index_rqu%addr%"
		})"_tv;

        auto val = json::parse(testStr);
        auto res = val->lookup<Text>("output");

        REQUIRE(res ==
                "dataNet://index_rqu/data/index_rqu&host=10.0.0.81&port=9745");
    }

    SECTION("Envs") {
#if ROCKETRIDE_PLAT_WIN
        // May be running without a login shell
        if (plat::env("HOMEDRIVE")) {
            auto testStr = R"({
				"vars": { "home": "$ENV[HOMEDRIVE,HOMEPATH]" },
				"include": ["%home%"]
			})"_tv;

            auto res =
                json::parse(testStr)->lookup<std::vector<Text>>("include");
            ;
            REQUIRE(res == std::vector{plat::env("HOMEDRIVE") +
                                       plat::env("HOMEPATH")});
        }
#else
        auto testStr = R"({
			"vars": { "home": "$ENV[HOME]" },
			"include": ["%home%"]
		})"_tv;

        auto res = json::parse(testStr)->lookup<std::vector<Text>>("include");
        ;
        REQUIRE(res == std::vector{plat::env("HOME")});
#endif
    }

    SECTION("Envs-Trailing") {
#if ROCKETRIDE_PLAT_WIN
        // May be running without a login shell
        if (plat::env("HOMEDRIVE")) {
            auto testStr = R"({
				"vars": { "home": "$ENV[HOMEDRIVE,HOMEPATH]/bobo" },
				"include": ["%home%"]
			})"_tv;

            auto res =
                json::parse(testStr)->lookup<std::vector<Text>>("include");
            ;
            REQUIRE(res == std::vector<Text>{plat::env("HOMEDRIVE") +
                                             plat::env("HOMEPATH") + "/bobo"});
        }
#else
        auto testStr = R"({
			"vars": { "home": "$ENV[HOME]/bobo" },
			"include": ["%home%"]
		})"_tv;

        auto res = json::parse(testStr)->lookup<std::vector<Text>>("include");
        ;
        REQUIRE(res == std::vector<Text>{plat::env("HOME") + "/bobo"});
#endif
    }
}
