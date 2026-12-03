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

TEST_CASE("entry::a field of the wrong type is an error") {
    // makeEntry and __fromJson are noexcept, but the json getters throw on a
    // field of the wrong type. That must come back as an error
    const Url parent{"rocketride.null://Stream"};

    auto withField = [](const char *key, json::Value value) {
        json::Value val(json::objectValue);
        val[key] = std::move(value);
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

//-----------------------------------------------------------------------------
// THE DECLARED CONTENT TYPE RIDES ON THE ENTRY, AND NO SERIALIZED FORM OF IT.
//
// The data connection sets the type a pipe was opened with through
// Entry.fromDict ("mimeType"), and the parse filter hands it to tika as its
// hint for the type and the charset. It is a hint for that open, not a
// property of the object: an entry's json never carries it, so nothing that
// stores or forwards an entry's json changes.
//-----------------------------------------------------------------------------
TEST_CASE("entry::the declared content type is read from json, never written") {
    const Url parent{"rocketride.null://Stream"};
    json::Value val(json::objectValue);
    val["mimeType"] = "text/plain; charset=UTF-8";

    SECTION("__fromJson sets it, parameters included") {
        Entry entry{parent / "upload.txt"};
        REQUIRE_FALSE(entry.mimeType);
        REQUIRE_NO_ERROR(Entry::__fromJson(entry, val, true));
        REQUIRE(entry.mimeType);
        REQUIRE(entry.mimeType() == "text/plain; charset=UTF-8");
    }

    SECTION("an entry's json leaves it out") {
        Entry entry{parent / "upload.txt"};
        REQUIRE_NO_ERROR(Entry::__fromJson(entry, val, true));
        json::Value out;
        REQUIRE_NO_ERROR(entry.__toJson(out));
        REQUIRE_FALSE(out.isMember("mimeType"));
    }

    SECTION("a reset clears it") {
        Entry entry{parent / "upload.txt"};
        REQUIRE_NO_ERROR(Entry::__fromJson(entry, val, true));
        entry.reset();
        REQUIRE_FALSE(entry.mimeType);
    }

    SECTION("a wrong type is an error, as for every field") {
        Entry entry{parent / "upload.txt"};
        json::Value bad(json::objectValue);
        bad["mimeType"] = json::Value(json::objectValue);
        REQUIRE(Entry::__fromJson(entry, bad, true));
    }
}

//-----------------------------------------------------------------------------
// A SYNC SCAN TYPE NOBODY DECLARED IS AN ERROR, NOT AN ABORT.
//
// Two readers take this field from outside the engine: the dict a Python
// SOURCE node returns from its scan (python_endpoint.source.cpp) and an entry
// read from json, which is what `Entry.fromDict` calls (entry.hpp). Both used
// `_fs`, which is fromString with Format::NOFAIL and a `.value()` on the end
// (string/from_string.h), so its ASSERTD fires in release builds too: a node
// answering `syncScanType: "oops"` ended the engine and every task in it.
//
// The case is at the CONVERSION rather than through either reader, and the
// reason is worth recording: both readers sit behind a SYNC capability
// (`Url::getCaps`, `isSyncEndpoint`) and no services file in this repository
// declares that capability, so no shipped node can reach either branch. The
// fix is still worth making - the next sync node would inherit the abort -
// and what a case can pin today is that the checked form refuses what the
// unchecked one died on, and still reads a real value.
//-----------------------------------------------------------------------------
TEST_CASE("entry::an unknown sync scan type is refused, not fatal") {
    // What the readers call now
    REQUIRE(_fsc<Entry::SyncScanType>("oops").hasCcode());
    REQUIRE(_fsc<Entry::SyncScanType>("").hasCcode());

    // And a real one still arrives: the refusal is not a refusal of
    // everything. The names are the enum's own (FULL, DELTA)
    auto full = _fsc<Entry::SyncScanType>("FULL");
    REQUIRE(full.hasValue());
    REQUIRE(*full == Entry::SyncScanType::FULL);
}

}  // namespace rocketride
