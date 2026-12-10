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

//-----------------------------------------------------------------------------
// WHAT THE PROVIDER RECORD ACTUALLY STORES.
//
// `__transform(const file::StatInfo &, StatInfo &)` keeps a stat twice: the
// two fields a caller reads directly (`size`, `isDir`, plus an id), and the
// whole thing as json under `internal`, through `_tj`.
//
// That json half has never been read back by anything. `file::StatInfo`
// declares a `__jsonSchema` but no json hook of its own, so `renderSchema`
// writes each member as `toJsonEx` makes it - and for the three
// `time::SystemStamp`s and the optional one that is the STRING fallback,
// text that a reader would have to parse again. A reader written for this
// batch could not round-trip it, so it is not in this batch; this case is
// the fact its replacement starts from.
//
// So: assert what the write certainly stores, and PRINT the record. The
// timestamps' own shape is not asserted on purpose - it is what the next
// person has to decide about, and a guess here would be a red test for
// something nobody has chosen yet.
//-----------------------------------------------------------------------------
TEST_CASE("transform::what a provider stat record stores") {
    ap::file::StatInfo original;
    original.size = 42;
    original.isDir = false;
    original.sizeOnDisk = 4096;
    original.inode = 7;
    original.volumeId = 9;

    engine::StatInfo stored;
    engine::__transform(original, stored);

    // The fields a caller reads without touching the json at all
    REQUIRE(stored.size == 42);
    REQUIRE_FALSE(stored.isDir);
    REQUIRE_FALSE(stored.id.empty());

    // The json record exists and carries the two members whose conversion
    // cannot fail - a number and a flag
    REQUIRE(stored.internal.isObject());
    REQUIRE(stored.internal.isMember("size"));
    REQUIRE(stored.internal["size"].asUInt64() == 42);
    REQUIRE(stored.internal.isMember("isDir"));
    REQUIRE_FALSE(stored.internal["isDir"].asBool());

    // AND THE WHOLE RECORD, printed rather than asserted: this is what a
    // reader would have to parse, timestamps included, and WARN prints with
    // or without a failure
    WARN("the stored record: " << stored.internal.stringify(false));
}
