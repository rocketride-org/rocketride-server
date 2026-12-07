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

#include "../store.h"

#ifdef ROCKETRIDE_PLAT_UNX
#include <unistd.h>
#endif

// A file system scan must not walk through a link to a directory: a link back
// up the tree must not repeat it, and a link out of the scanned folder must
// not pull the outside files in. A link to a file stays in the scan (#3720)
TEST_CASE("store::filesys::scan::links") {
#ifdef ROCKETRIDE_PLAT_UNX
    using engine::store::filter::filesys::filesys::IFilterEndpoint;

    // Start from an empty folder and remove it at the end: the test folder
    // can be left over from an earlier run
    const auto base = testPath() / "symlink-scan";
    const auto removeBase = [&] {
        std::error_code ec;
        std::filesystem::remove_all(base, ec);
    };
    removeBase();
    util::Guard cleanup{[&] { removeBase(); }};

    const auto root = base / "root";
    const auto outside = base / "outside";
    REQUIRE(!file::mkdir(root / "sub"));
    REQUIRE(!file::mkdir(outside));
    REQUIRE(!file::put(root / "f1.txt", "data"_tv));
    REQUIRE(!file::put(root / "sub" / "f2.txt", "data"_tv));
    REQUIRE(!file::put(outside / "o.txt", "data"_tv));
    REQUIRE(::symlink("..", (root / "sub" / "up").plat().c_str()) == 0);
    REQUIRE(::symlink(outside.plat().c_str(), (root / "out").plat().c_str()) ==
            0);
    REQUIRE(::symlink("f1.txt", (root / "flink").plat().c_str()) == 0);

    // A link to the scan root
    const auto rootLink = base / "root-link";
    REQUIRE(::symlink("root", rootLink.plat().c_str()) == 0);

    IFilterEndpoint::FactoryArgs args;
    IFilterEndpoint endpoint(args);

    // Walk the tree the way the scanner does, scanning every container the
    // endpoint reports. The walk stops after a fixed number of containers, so
    // a scan that follows the link back up the tree fails instead of running
    // on
    struct Walk {
        std::vector<Text> objects;
        size_t containers = 0;
    };
    const size_t maxContainers = 32;
    const auto walk = [&](const Path &start) {
        Walk result;
        std::vector<std::pair<Path, Text>> queue{{start, {}}};
        for (; result.containers < queue.size() &&
               result.containers < maxContainers;
             ++result.containers) {
            Path dir = queue[result.containers].first;
            const Text prefix = queue[result.containers].second;
            REQUIRE_NO_ERROR(endpoint.scanObjects(dir, [&](Entry &object) {
                Text name = prefix;
                name += object.name();
                if (object.isContainer())
                    queue.push_back({dir / object.name(), name + "/"});
                else
                    result.objects.push_back(name);
                return Error{};
            }));
        }
        std::sort(result.objects.begin(), result.objects.end());
        return result;
    };

#ifdef ROCKETRIDE_PLAT_MAC
    // macOS skips a link to a directory, as Windows does by default
    const std::vector<Text> expected = {"f1.txt", "flink", "sub/f2.txt"};
#else
    // Linux lists a link to a directory as one object and does not walk it
    const std::vector<Text> expected = {"f1.txt", "flink", "out", "sub/f2.txt",
                                        "sub/up"};
#endif

    // The root reached directly, and through a link to it, which is what an
    // include such as "<link>/*" scans
    for (const auto &start : {root, rootLink}) {
        const auto result = walk(start);

        // On every platform: the walk ends well within its bound, each file
        // and the link to a file are there once, and nothing is listed
        // through a link to a directory
        CHECK(result.containers < maxContainers);
        for (const auto name : {"f1.txt", "flink", "sub/f2.txt"})
            CHECK(std::count(result.objects.begin(), result.objects.end(),
                             Text{name}) == 1);
        for (const auto &name : result.objects) {
            INFO(name);
            CHECK_FALSE(name.startsWith("out/"));
            CHECK_FALSE(name.startsWith("sub/up/"));
        }

        CHECK(result.objects == expected);
    }

    // An include with no wildcard, such as "<base>/root-link", starts the
    // scan at the parent folder, so the selected link arrives as an entry
    // like any other. On macOS it is skipped and nothing under it is listed;
    // Linux lists it as one object and does not walk it. To scan through such
    // a link, select the real folder or "<link>/*"
    {
        const auto result = walk(base);
        CHECK(result.containers < maxContainers);

        std::vector<Text> fromLink;
        for (const auto &name : result.objects)
            if (name == "root-link" || name.startsWith("root-link/"))
                fromLink.push_back(name);
#ifdef ROCKETRIDE_PLAT_MAC
        CHECK(fromLink.empty());
#else
        CHECK(fromLink == std::vector<Text>{"root-link"});
#endif
    }
#endif
}
