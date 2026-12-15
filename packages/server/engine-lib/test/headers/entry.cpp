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

//-----------------------------------------------------------------------------
// A SYNC SCAN TYPE NOBODY DECLARED IS AN ERROR, NOT AN ABORT.
//
// Two readers take this field from outside the engine: the dict a Python
// SOURCE node returns from its scan (python-endpoint.source.cpp) and an entry
// read from json, which is what `Entry.fromDict` calls (entry.hpp). Both used
// `_fs`, which is fromString with Format::NOFAIL and a `.value()` on the end
// (string/fromString.h), so its ASSERTD fires in release builds too: a node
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

//-----------------------------------------------------------------------------
// THE CALLER'S OWN FIELDS (objinfo customMetadata) RIDE THE ENTRY, APART FROM
// THE METADATA PARSE MERGES INTO, AND SURVIVE A JSON ROUND TRIP (a sub-pipe or
// a pipe file reads an entry back from its json)
//-----------------------------------------------------------------------------
TEST_CASE("entry::customMetadata is read, written and reset") {
    const Url parent{"null://Stream"};
    json::Value fields(json::objectValue);
    fields["owner"] = "alice";

    json::Value val(json::objectValue);
    val["name"] = "a.txt";
    val["customMetadata"] = fields;

    auto entry = Entry::makeEntry(parent, val);
    REQUIRE(entry.hasValue());
    REQUIRE(entry->customMetadata() == fields);
    REQUIRE_FALSE(entry->metadata);

    json::Value out;
    REQUIRE_NO_ERROR(entry->__toJson(out));
    REQUIRE(out["customMetadata"] == fields);

    entry->reset();
    REQUIRE_FALSE(entry->customMetadata);

    // Only a map: a list or a string is refused where it is read
    val["customMetadata"] = json::Value(json::arrayValue);
    REQUIRE(Entry::makeEntry(parent, val).hasCcode());
    val["customMetadata"] = "owner";
    REQUIRE(Entry::makeEntry(parent, val).hasCcode());
}
