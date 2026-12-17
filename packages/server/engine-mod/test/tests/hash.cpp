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

// The expected hashes below are the reference vectors for the filter.
TEST_CASE("store::hash") {
    //-----------------------------------------------------------------
    // Text section
    //-----------------------------------------------------------------
    SECTION("text") {
        IFilterTest filter({"rocketride.hash"_itv});

        auto text = "Lorem ipsum"_tv;

        // An expected data by the input text to calculate SHA512:
        //   5441472d5342474e0000000019000000 TAG-SBGN........
        //   01000000080000000000000000000000 ................
        //   000000000000000000               .........
        //   5441472d53444154000000000b000000 TAG-SDAT........
        //   4c6f72656d20697073756d           Lorem ipsum
        //   5441472d53454e440000000000000000 TAG-SEND........
        // An expected hash calculated with an external tool:
        // https://emn178.github.io/online-tools/sha512.html
        auto expectedHash = _fs<crypto::Sha512Hash>(
            "e2e9cdde07e34612b5a6a81aa41e065fbc8ba5c6dbfd637314b9f2349263dc4a30"
            "37bad914f766075e423b5061538adc9650ca25a318c323d9bef4c8940498a4");

        REQUIRE_NO_ERROR(filter.writeTagData("test.txt"_tv, text,
                                             IFilterTest::DefaultFlags));

        const auto &entry = filter.getEntry();

        REQUIRE(entry.componentId);
        REQUIRE(entry.componentId.hash() == expectedHash);
    }

    //-----------------------------------------------------------------
    // Text section
    //-----------------------------------------------------------------
    SECTION("partitioned text vs full text") {
        IFilterTest filter({"rocketride.hash"_itv});

        // APPLAT-4352 SHA-512 Signature Change changes the way of computing
        // hash. now it is computed only from data part but not from tags. So if
        // we send pure data or data split with tags the result should be the
        // same

        auto partText = {
            "Lorem ipsum dolor sit amet, consectetur adipiscing elit, "_tv,
            "sed do eiusmod tempor incididunt ut labore et dolore magna aliqua. "_tv,
            "Ut enim ad minim veniam, quis nostrud exercitation ullamco laboris nisi ut aliquip ex ea commodo consequat. "_tv,
            "Duis aute irure dolor in reprehenderit in voluptate velit esse cillum dolore eu fugiat nulla pariatur. "_tv,
            "Excepteur sint occaecat cupidatat non proident, sunt in culpa qui officia deserunt mollit anim id est laborum."_tv,
        };

        auto fullText =
            "Lorem ipsum dolor sit amet, consectetur adipiscing elit, "
            "sed do eiusmod tempor incididunt ut labore et dolore magna "
            "aliqua. "
            "Ut enim ad minim veniam, quis nostrud exercitation ullamco "
            "laboris nisi ut aliquip ex ea commodo consequat. "
            "Duis aute irure dolor in reprehenderit in voluptate velit esse "
            "cillum dolore eu fugiat nulla pariatur. "
            "Excepteur sint occaecat cupidatat non proident, sunt in culpa qui "
            "officia deserunt mollit anim id est laborum.";

        const auto &entry = filter.getEntry();

        REQUIRE_NO_ERROR(filter.writeTagData("test.txt"_tv, partText,
                                             IFilterTest::DefaultFlags));
        REQUIRE(entry.componentId);
        auto partTextHash = entry.componentId.hash();

        REQUIRE_NO_ERROR(filter.writeTagData("test.txt"_tv, fullText,
                                             IFilterTest::DefaultFlags));
        REQUIRE(entry.componentId);
        auto fullTextHash = entry.componentId.hash();

        REQUIRE(partTextHash == fullTextHash);
    }

    //-----------------------------------------------------------------
    // Text section
    //-----------------------------------------------------------------
    SECTION("file") {
        IFilterTest filter({"rocketride.hash"_itv});

        auto file = "ocr.bmp"_tv;

        // An expected data by the input text to calculate SHA512:
        //   5441472d5342474e0000000019000000 TAG-SBGN........
        //   01000000080000000000000000000000 ................
        //   000000000000000000               .........
        //   5441472d534441540000000000000400 TAG-SDAT........
        //   <256k (MAX_IOSIZE) part of file>
        //   5441472d5344415400000000665b0300 TAG-SDAT....f[..
        //   <rest part of file>
        //   5441472d53454e440000000000000000 TAG-SEND........
        // An expected hash calculated with an external tool:
        // https://emn178.github.io/online-tools/sha512_file_hash.html
        auto expectedHash = _fs<crypto::Sha512Hash>(
            "2cef34b4cd0d487008cca7c8b7ab814a11b9cc352503d0c3603860b21c31efc294"
            "8287c8894a6c1ed0549e63835cc0a751f57fc9d4c0f8312c45a846a8e587eb");

        REQUIRE_NO_ERROR(filter.sendFile(file));

        const auto &entry = filter.getEntry();

        REQUIRE(entry.componentId);
        REQUIRE(entry.componentId.hash() == expectedHash);
    }
}
