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

TEST_CASE("entry::a field of the wrong type is an error") {
    // makeEntry and __fromJson are noexcept, but the json getters throw on a
    // field of the wrong type. That must come back as an error
    const Url parent{"null://Stream"};

    auto withField = [](const char *key, json::Value value) {
        json::Value val(json::objectValue);
        val[key] = _mv(value);
        return val;
    };

    SECTION("makeEntry") {
        REQUIRE(Entry::makeEntry(parent, withField("name", "ok.txt")).hasValue());

        REQUIRE(Entry::makeEntry(parent, withField("name", json::objectValue))
                    .hasCcode());
        REQUIRE(Entry::makeEntry(parent, withField("size", -1)).hasCcode());
        REQUIRE(Entry::makeEntry(parent, withField("flags", "x")).hasCcode());
    }

    SECTION("__fromJson") {
        Entry entry{parent / "seed.txt"};
        REQUIRE_NO_ERROR(Entry::__fromJson(entry, withField("size", 10), true));
        REQUIRE(entry.size() == 10);

        REQUIRE(Entry::__fromJson(entry, withField("name", json::objectValue),
                                  true));
        REQUIRE(Entry::__fromJson(entry, withField("size", -1), true));
        REQUIRE(Entry::__fromJson(entry, withField("flags", "x"), true));
    }
}
