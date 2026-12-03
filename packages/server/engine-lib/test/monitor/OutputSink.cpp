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

// The output sink's line splitter (R299 part C): what node output becomes
// before it reaches the server's reader. The sink itself, on a real engine,
// is tested from Python (tests/rocketlib/test_frame_injection.py)

namespace {
using engine::monitor::LineSplitter;

/// Feed the pieces in order, then end any held line
std::string split(std::initializer_list<std::string_view> pieces,
                  size_t maxLine = 1024) {
    LineSplitter splitter{maxLine};
    std::string out;
    for (auto piece : pieces) splitter.feed(piece, out);
    splitter.flush(out);
    return out;
}
}  // namespace

TEST_CASE("monitor::sink::splitter") {
    SECTION("a '>' that starts a line is escaped, wherever the line starts") {
        REQUIRE(split({">EXIT*0*bye\n"}) == "\\>EXIT*0*bye\n");
        REQUIRE(split({"x\n>EXIT*0*bye\n"}) == "x\n\\>EXIT*0*bye\n");
        REQUIRE(split({"x\r\n>SSE*{}\n"}) == "x\r\n\\>SSE*{}\n");
        REQUIRE(split({"  \t>DBG*x\n"}) == "  \t\\>DBG*x\n");
        REQUIRE(split({"a\r>EXIT\n"}) == "a\r\\>EXIT\n");
    }

    SECTION("a '>' inside a line is left alone") {
        REQUIRE(split({"a > b\n", "x>y\n"}) == "a > b\nx>y\n");
        REQUIRE(split({"\\>EXIT\n"}) == "\\>EXIT\n");
    }

    SECTION("a line split across reads is escaped as one") {
        REQUIRE(split({"x\n", ">", "EXIT*0\n"}) == "x\n\\>EXIT*0\n");
        REQUIRE(split({"x", "\n", ">EXIT\n"}) == "x\n\\>EXIT\n");
        REQUIRE(split({"ab", "c>d\n"}) == "abc>d\n");
    }

    SECTION("only whole lines are written: an unfinished one is held") {
        LineSplitter splitter{1024};
        std::string out;
        splitter.feed("one\ntwo", out);
        REQUIRE(out == "one\n");
        REQUIRE(splitter.pending());
        splitter.feed(" more\n", out);
        REQUIRE(out == "one\ntwo more\n");
        REQUIRE_FALSE(splitter.pending());
    }

    SECTION("an unfinished line ended by the sink starts the next line") {
        LineSplitter splitter{1024};
        std::string out;
        splitter.feed("no end", out);
        splitter.flush(out);
        splitter.feed(">EXIT*0\n", out);
        REQUIRE(out == "no end\n\\>EXIT*0\n");
        // Nothing held, nothing written
        splitter.flush(out);
        REQUIRE(out == "no end\n\\>EXIT*0\n");
    }

    SECTION("a line at the longest a line may be is ended there") {
        // The tail of a long line starts a line of its own: escaped too
        REQUIRE(split({"aaaa>EXIT\n"}, 4) == "aaaa\n\\>EX\nIT\n");
        REQUIRE(split({std::string(10, 'z') + "\n"}, 4) == "zzzz\nzzzz\nzz\n");
    }
}
