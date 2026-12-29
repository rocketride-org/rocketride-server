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

#include <unistd.h>

// The directory scanner never returns a link to a directory, on Linux and on
// macOS alike, so nothing that walks a tree with it can descend through the
// link: round a loop back up the tree, or out of it (#3720)
TEST_CASE("file::scan::File links") {
    struct Kind {
        bool isRegular = false;
        bool isDir = false;
        bool isLink = false;
    };

    // Start from an empty folder and remove it at the end: the test folder
    // can be left over from an earlier run
    const auto base = testPath() / "scan-links";
    const auto removeBase = [&] {
        std::error_code ec;
        std::filesystem::remove_all(base, ec);
    };
    removeBase();
    util::Guard cleanup{[&] { removeBase(); }};

    const auto root = base / "root";
    REQUIRE(!file::mkdir(root / "sub"));
    REQUIRE(!file::put(root / "file.txt", "data"_tv));
    REQUIRE(::symlink("..", (root / "up").plat().c_str()) == 0);
    REQUIRE(::symlink("up", (root / "uplink").plat().c_str()) == 0);
    REQUIRE(::symlink("file.txt", (root / "flink").plat().c_str()) == 0);

    const auto rootLink = base / "root-link";
    REQUIRE(::symlink("root", rootLink.plat().c_str()) == 0);

    const auto list = [](const file::Path &dir) {
        std::map<Text, Kind> entries;
        file::FileScanner scanner(dir / "*");
        REQUIRE(!scanner.open());
        while (auto entry = scanner.next())
            entries[entry->first] = {entry->second.isRegular,
                                     entry->second.isDir, entry->second.isLink};
        return entries;
    };

    // The root is listed the same whether it is reached directly or through
    // a link to it: only the entries themselves are not followed
    for (const auto &dir : {root, rootLink}) {
        const auto entries = list(dir);
        REQUIRE(entries.size() == 3);

        REQUIRE(entries.count("file.txt"));
        CHECK(entries.at("file.txt").isRegular);
        CHECK_FALSE(entries.at("file.txt").isLink);

        REQUIRE(entries.count("sub"));
        CHECK(entries.at("sub").isDir);
        CHECK_FALSE(entries.at("sub").isLink);

        // The link to the parent directory is not returned at all, and
        // neither is a link to that link
        CHECK_FALSE(entries.count("up"));
        CHECK_FALSE(entries.count("uplink"));

        // A link to a file is listed and is not a directory. Linux reports
        // the link, macOS the file it points to
        REQUIRE(entries.count("flink"));
        CHECK_FALSE(entries.at("flink").isDir);
    }
}
