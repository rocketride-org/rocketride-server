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
#include <sys/stat.h>
#include <unistd.h>
#endif

TEST_CASE("store::filesys::scan") {
#ifdef ROCKETRIDE_PLAT_UNX
    using engine::store::filter::filesys::filesys::IFilterEndpoint;

    auto root = testPath() / "fifo-scan";
    REQUIRE(!file::mkdir(root));

    const auto regularPath = root / "regular.txt";
    const auto fifoPath = root / "named-pipe";
    const auto linkPath = root / "regular-link";

    REQUIRE(!file::put(regularPath, "data"_tv));
    REQUIRE(::mkfifo(fifoPath.plat().c_str(), 0600) == 0);
    REQUIRE(::symlink("regular.txt", linkPath.plat().c_str()) == 0);

    IFilterEndpoint::FactoryArgs args;
    IFilterEndpoint endpoint(args);

    Path scanPath = root;
    std::vector<Text> names;
    REQUIRE_NO_ERROR(endpoint.scanObjects(scanPath, [&](Entry &object) {
        names.push_back(object.name());
        return Error{};
    }));

    const auto hasName = [&](TextView name) {
        return std::find(names.begin(), names.end(), name) != names.end();
    };

    CHECK(hasName("regular.txt"));
    CHECK(hasName("regular-link"));
    CHECK_FALSE(hasName("named-pipe"));
#endif
}
