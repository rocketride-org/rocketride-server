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

TEST_CASE("string::StrView") {
    SECTION("tokenize") {
        using namespace string::view;

        SECTION("Tokenize enum") {
            auto result = tokenizeEnum<0, 5>("A = 4, B = 2, C = 1"_tv);
            REQUIRE(result[0] == "");
            REQUIRE(result[1] == "C");
            REQUIRE(result[2] == "B");
            REQUIRE(result[3] == "");
            REQUIRE(result[4] == "A");
        }

        SECTION("tokenize comma delimited array") {
            auto result = tokenizeArray<3>("1,2,3"_tv, ',');
            REQUIRE(result[0] == "1");
            REQUIRE(result[1] == "2");
            REQUIRE(result[2] == "3");
        }

        SECTION("Constexpr tokenize comma delimited array empty portions") {
            auto result = tokenizeArray<3>(",,3"_tv, ',');
            REQUIRE(result[0] == "");
            REQUIRE(result[1] == "");
            REQUIRE(result[2] == "3");
        }

        SECTION(
            "Constexpr tokenize comma delimited array empty portions, 1 "
            "comma") {
            auto result = tokenizeArray<3>(",2"_tv, ',');
            REQUIRE(result[0] == "");
            REQUIRE(result[1] == "2");
            REQUIRE(result[2] == "");
        }

        SECTION(
            "Constexpr tokenize comma delimited more fields then specifiers") {
            REQUIRE(tokenizeArray<1>("1,2,3,4,5,6"_tv, ',') ==
                    std::array{"1,2,3,4,5,6"_tv});
            REQUIRE(tokenizeArray<2>("1,2,3,4,5,6"_tv, ',') ==
                    std::array{"1"_tv, "2,3,4,5,6"_tv});
            REQUIRE(tokenizeArray<3>("1,2,3,4,5,6"_tv, ',') ==
                    std::array{"1"_tv, "2"_tv, "3,4,5,6"_tv});
        }

        SECTION("Split at position") {
            auto result = splitAtPosition("01234567890abc"_tv, 5);
            REQUIRE(result.left == "01234");
            REQUIRE(result.right == "67890abc");

            _const auto check = SplitResult<char>{"01234"_tv, "67890abc"_tv};
            REQUIRE(check == result);
        }

        SECTION("Split at token") {
            auto result = splitAtToken("01234567890abc"_tv, "789"_tv);
            REQUIRE(result.left == "0123456");
            REQUIRE(result.right == "0abc");

            _const auto check = SplitResult<char>{"0123456"_tv, "0abc"_tv};
            REQUIRE(check == result);
        }
    }

    SECTION("Trim") {
        SECTION("trimLeading") {
            REQUIRE(TextView{"...txt"}.trimLeading(".") == "txt");
            REQUIRE(TextView{"...txt"}.trimLeading<Text>({'.'}) == "txt");
        }

        SECTION("trimTrailing") {
            REQUIRE(TextView{"...txt"}.trimTrailing("txt") == "...");
            REQUIRE(TextView{"...txt"}.trimTrailing<Text>({'t', 'x', 't'}) ==
                    "...");

            REQUIRE(TextView{"...txt"}.trimTrailing("TXT") == "...txt");
            REQUIRE(TextView{"...txt"}.trimTrailing<Text>({'T', 'X', 'T'}) ==
                    "...txt");
            REQUIRE(TextView{"...txt"}.trimTrailing("TXT", false) == "...");
            REQUIRE(TextView{"...txt"}.trimTrailing<Text>({'T', 'X', 'T'},
                                                          false) == "...");
        }
    }

    SECTION("Equality") {
        SECTION("Empty view") {
            REQUIRE(TextView{} == TextView{});
            REQUIRE(""_tv == ""_tv);
            REQUIRE(TextView{} == ""_tv);
            REQUIRE(""_tv == TextView{});
        }

        REQUIRE("abc"_tv == "abc"_tv);
        REQUIRE_FALSE("abc"_tv == "ABC"_tv);
        REQUIRE_FALSE("abc"_tv == ""_tv);
        REQUIRE_FALSE(""_tv == "abc"_tv);
    }
}
