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

// Coverage for the Str class in apLib
TEST_CASE("string::Str") {
    SECTION("split") {
        auto comps = Text(",1,2,3,4,").split(',');
        REQUIRE(comps == std::vector<Text>{"1", "2", "3", "4"});
        comps = Text(",1,2,3,4,").split(',', true);
        REQUIRE(comps == std::vector<Text>{"", "1", "2", "3", "4", ""});
    }

    SECTION("concat") {
        REQUIRE(concat(std::vector<Text>{"1", "2", "3", "4"}, ",") ==
                "1,2,3,4");
        REQUIRE(concat(std::vector<Text>{"1", "2", "3", "4"}, "") ==
                "1234");
        REQUIRE(concat(std::vector<Text>{"1", "2", "", "4"}, ",", false) ==
                "1,2,4");
        REQUIRE(concat(std::vector<Text>{"1", "2", "", "4"}, ",", true) ==
                "1,2,,4");
    }

    SECTION("endsWith") {
        REQUIRE(Text("There once was a").endsWith("once was a"));
        REQUIRE(Text("There once was a").endsWith("nce was a"));
        REQUIRE(Text("There once was a").endsWith("ce was a"));
        REQUIRE(Text("There once was a").endsWith("e was a"));
        REQUIRE(Text("There once was a").endsWith("a"));

        REQUIRE(!Text("There once was a").endsWith(""));

        REQUIRE(Text("There once was a").endsWith("once was A", false));
        REQUIRE(Text("There once was a").endsWith("nce Was a", false));
        REQUIRE(Text("There once was a").endsWith("cE was a", false));
        REQUIRE(Text("There once was a").endsWith("e was A", false));
        REQUIRE(Text("There once was a").endsWith("A", false));

        REQUIRE(!Text("There once was a").endsWith("once was A", true));
        REQUIRE(!Text("There once was a").endsWith("nce Was a", true));
        REQUIRE(!Text("There once was a").endsWith("cE was a", true));
        REQUIRE(!Text("There once was a").endsWith("e was A", true));
        REQUIRE(!Text("There once was a").endsWith("A", true));
    }

    SECTION("startsWith") {
        REQUIRE(Text("There once was a").startsWith("There once was a"));
        REQUIRE(Text("There once was a").startsWith("There once "));
        REQUIRE(Text("There once was a").startsWith("There "));
        REQUIRE(Text("There once was a").startsWith("T"));

        REQUIRE(!Text("There once was a").startsWith(""));

        REQUIRE(
            Text("There once was a").startsWith("there Once was a", false));
        REQUIRE(Text("There once was a").startsWith("there once ", false));
        REQUIRE(Text("There once was a").startsWith("ThErE", false));
        REQUIRE(Text("There once was a").startsWith("t", false));

        REQUIRE(
            !Text("There once was a").startsWith("there Once was a", true));
        REQUIRE(!Text("There once was a").startsWith("there once ", true));
        REQUIRE(!Text("There once was a").startsWith("ThErE", true));
        REQUIRE(!Text("There once was a").startsWith("t", true));
    }

    SECTION("replaceAnyOf") {
        REQUIRE(Text("ABCDEF").replaceAnyOf("ACF", 'X') == "XBXDEX");
    }

    SECTION("Append rvalue") {
        Text lh;
        Text rh("right");
        // Empty string on left-hand side of append(&&) should move
        // right-hand side
        lh.append(_mv(rh));
        REQUIRE(lh == "right");
        REQUIRE(rh.empty());
    }

    SECTION("substr") {
        using string::npos;
        Text str("excellent");

        // Test both substr and substrView
        auto verify = [&](size_t pos, size_t count, TextView expected) {
            REQUIRE(str.substr(pos, count) == expected);
            REQUIRE(str.substrView(pos, count) == expected);
        };

        verify(0, 0, {});
        verify(0, npos, str);
        verify(str.length(), 42, {});

        verify(0, 5, "excel"_tv);
        verify(1, 5, "xcell"_tv);

        verify(6, 3, "ent"_tv);
        verify(6, 4, "ent"_tv);
    }
}
