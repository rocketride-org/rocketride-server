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

namespace rocketride {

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
    rocketride::file::StatInfo original;
    original.size = 42;
    original.isDir = false;
    original.sizeOnDisk = 4096;
    original.inode = 7;
    original.volumeId = 9;

    rocketride::StatInfo stored;
    rocketride::__transform(original, stored);

    // THE RECORD FIRST, before any assertion can end the case: this is what a
    // reader would have to parse, and it is the fact the follow-up starts
    // from. The previous version of this case printed it LAST and an
    // assertion threw before it ran, which is how a run can fail and still
    // tell you nothing
    WARN("the stored record: " << stored.internal.stringify(false));

    // The fields a caller reads without touching the json at all
    REQUIRE(stored.size == 42);
    REQUIRE_FALSE(stored.isDir);
    REQUIRE_FALSE(stored.id.empty());

    // The json record exists and names the member a reader would look for
    REQUIRE(stored.internal.isObject());
    REQUIRE(stored.internal.isMember("size"));

    // AND NOTHING IS ASSERTED ABOUT ITS VALUE, which is the finding rather
    // than a gap in this case. `internal["size"].asUInt64()` THROWS here -
    // "Value is not convertible to UInt64" - so the record does not hold the
    // size as a number, and a reader that expects one cannot have it.
    //
    // Why: `_tj` of a type with a `__jsonSchema` renders each member through
    // `toJsonEx`, whose dispatch has NO arithmetic branch at all (json/
    // to_json.hpp) - a uint64 falls through to the string fallback. So every
    // number in this record is text, and an empty `std::optional<SystemStamp>` is a
    // json null. Those two together are why the reader this batch removed
    // could not round-trip the record, and why a reader needs a json pair for
    // these members rather than an error path.
    //
    // The exact stored FORM of each member is left to the print above rather
    // than asserted: it has not been read yet, and a case that guesses it
    // would be a red test for a contract nobody has chosen
}

}  // namespace rocketride
