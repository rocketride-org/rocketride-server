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

TEST_CASE("memory::Data") {
    SECTION("std::vector<char>") {
        std::vector<char> stuff = {'a', 'b', 'c', 'd'};

        memory::DataView<char> proxy(stuff);

        REQUIRE(proxy.at(0) == 'a');
        REQUIRE(proxy.at(1) == 'b');
        REQUIRE(proxy.at(2) == 'c');
        REQUIRE(proxy.at(3) == 'd');

        stuff[0] = 'g';

        REQUIRE(proxy.at(0) == 'g');
    }

    SECTION("Slice copy") {
        std::array<char, 512> data;
        std::fill(data.begin(), data.begin() + 256, 'A');
        std::fill(data.begin() + 256, data.end(), 'B');
        memory::DataView<char> proxy(data);

        auto slice1 = proxy.sliceAt(0, 256);
        auto slice2 = proxy.sliceAt(256);

        REQUIRE(slice1.size() == 256);
        REQUIRE(slice2.size() == 256);

        REQUIRE(util::allOf(slice1, [](auto &chr) { return chr == 'A'; }));
        REQUIRE(util::allOf(slice2, [](auto &chr) { return chr == 'B'; }));

        std::fill(slice1.begin(), slice1.end(), 'C');
        std::fill(slice2.begin(), slice2.end(), 'D');

        REQUIRE(util::allOf(slice1, [](auto &chr) { return chr == 'C'; }));
        REQUIRE(util::allOf(slice2, [](auto &chr) { return chr == 'D'; }));

        REQUIRE(std::all_of(data.begin(), data.begin() + 256,
                            [](auto chr) { return chr == 'C'; }));
        REQUIRE(std::all_of(data.begin() + 256, data.end(),
                            [](auto chr) { return chr == 'D'; }));
    }
}
