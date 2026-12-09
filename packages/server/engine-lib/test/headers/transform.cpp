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
// A STORED STAT RECORD THAT CANNOT BE READ IS NOT FATAL.
//
// `StatInfo::internal` is a record the engine itself wrote with `_tj` - the
// other half of this very conversion - so nothing a caller sends reaches it.
// It was read back with `_fj`, the non-Ex dispatch, whose ASSERTD checks in
// release builds too: a record that had been corrupted or hand-edited ended
// the whole engine inside a conversion.
//
// The conversion CANNOT return an error - `ap::transform` ignores what a
// `__transform` hands back, so this protocol has no error channel at all -
// so what it does instead is leave the target as the caller had it and say
// so on the json channel. This case pins both halves of that: the target is
// untouched, and the process is still here to assert it.
//-----------------------------------------------------------------------------
TEST_CASE("transform::a stored stat record that cannot be read is not fatal") {
    SECTION("a record of the wrong shape leaves the target alone") {
        // A member of the wrong TYPE, which is what the json getters throw
        // on (the same shape entry.cpp's own cases use): a size that is text
        engine::StatInfo stored;
        stored.internal["size"] = "not a number";

        // What the caller had before the conversion, which it must still
        // have afterwards: a zeroed stat would be a file that looks empty
        ap::file::StatInfo fs;
        fs.size = 123;
        fs.isDir = true;

        engine::__transform(stored, fs);

        REQUIRE(fs.size == 123);
        REQUIRE(fs.isDir);
    }

    SECTION("a record the engine wrote round-trips, which is the control") {
        ap::file::StatInfo original;
        original.size = 42;
        original.isDir = false;

        // The _tj half writes the record...
        engine::StatInfo stored;
        engine::__transform(original, stored);
        REQUIRE(stored.internal.isObject());

        // ...and the checked half reads it back
        ap::file::StatInfo back;
        engine::__transform(stored, back);
        REQUIRE(back.size == 42);
        REQUIRE_FALSE(back.isDir);
    }
}
